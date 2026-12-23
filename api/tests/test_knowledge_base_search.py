"""Search must return an organization's best chunks at every data size.

The ivfflat index looks at one of 100 lists by default and applies the
organization filter afterwards, so small accounts got too few or no results.
"""

import math
import random

import pytest
from sqlalchemy import text

from api.db.models import (
    KnowledgeBaseChunkModel,
    KnowledgeBaseDocumentModel,
    OrganizationModel,
    UserModel,
)

DIMENSIONS = 1536


def _vector(seed: int) -> list[float]:
    rng = random.Random(seed)
    values = [rng.gauss(0, 1) for _ in range(DIMENSIONS)]
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


async def _add_document(session, *, name: str, seeds: range, is_active: bool = True):
    organization = OrganizationModel(provider_id=f"kb-search-{name}")
    user = UserModel(provider_id=f"kb-search-user-{name}")
    session.add_all([organization, user])
    await session.flush()
    document = KnowledgeBaseDocumentModel(
        organization_id=organization.id,
        created_by=user.id,
        document_uuid=f"kb-search-doc-{name}",
        filename=f"{name}.txt",
        file_size_bytes=1,
        file_hash=name,
        mime_type="text/plain",
        processing_status="completed",
        is_active=is_active,
    )
    session.add(document)
    await session.flush()
    session.add_all(
        KnowledgeBaseChunkModel(
            document_id=document.id,
            organization_id=organization.id,
            chunk_text=f"{name} {index}",
            chunk_index=index,
            chunk_metadata={},
            embedding_model="test-model",
            embedding_dimension=DIMENSIONS,
            embedding=_vector(seed),
        )
        for index, seed in enumerate(seeds)
    )
    await session.flush()
    return organization, document


@pytest.mark.parametrize("neighbours", [0, 8])
@pytest.mark.asyncio
async def test_search_returns_full_page_with_best_match_first(
    async_session, db_session, neighbours
):
    organization, _ = await _add_document(
        async_session, name="mine", seeds=range(0, 40)
    )
    for i in range(neighbours):
        await _add_document(
            async_session,
            name=f"other-{i}",
            seeds=range(1000 * (i + 1), 1000 * (i + 1) + 40),
        )

    # With statistics, PostgreSQL picks the ivfflat index at these sizes.
    await async_session.execute(text("ANALYZE knowledge_base_chunks"))

    for seed in range(0, 40, 5):
        results = await db_session.search_similar_chunks(
            query_embedding=_vector(seed),
            organization_id=organization.id,
            limit=3,
            embedding_model="test-model",
        )
        assert len(results) == 3
        assert results[0]["chunk_text"] == f"mine {seed}"
        assert results[0]["similarity"] == pytest.approx(1, abs=1e-4)
        assert all(r["chunk_text"].startswith("mine ") for r in results)
        similarities = [r["similarity"] for r in results]
        assert similarities == sorted(similarities, reverse=True)


@pytest.mark.asyncio
async def test_search_honours_document_filters(async_session, db_session):
    organization, document = await _add_document(
        async_session, name="active", seeds=range(0, 5)
    )
    inactive_org, _ = await _add_document(
        async_session, name="inactive", seeds=range(0, 5), is_active=False
    )

    found = await db_session.search_similar_chunks(
        query_embedding=_vector(0),
        organization_id=organization.id,
        document_uuids=[document.document_uuid],
    )
    assert len(found) == 5
    assert (
        await db_session.search_similar_chunks(
            query_embedding=_vector(0),
            organization_id=organization.id,
            document_uuids=["someone-elses-document"],
        )
        == []
    )
    assert (
        await db_session.search_similar_chunks(
            query_embedding=_vector(0), organization_id=inactive_org.id
        )
        == []
    )
