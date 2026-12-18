import argparse
import hashlib
import json
from pathlib import Path

import psycopg
from omegaconf import OmegaConf
from pgvector.psycopg import register_vector

from nimbusdesk.agent.chunking import split_text
from nimbusdesk.agent.embeddings import embed_documents
from nimbusdesk.config import PROJECT_ROOT, load_config


def index_knowledge(
    namespace: str = "default",
    data_path: Path | None = None,
) -> None:
    config = load_config()

    if data_path is None:
        data_path = PROJECT_ROOT / "data" / "knowledge.jsonl"

    raw_data = data_path.read_bytes()

    documents = [
        json.loads(line)
        for line in raw_data.decode("utf-8").splitlines()
        if line.strip()
    ]

    # Версия индекса учитывает корпус и параметры обработки
    index_config = {
        "embedding": OmegaConf.to_container(
            config.embedding, resolve=True
        ),
        "chunking": OmegaConf.to_container(
            config.chunking, resolve=True
        ),
    }

    fingerprint = hashlib.sha256(
        raw_data + json.dumps(
            index_config, sort_keys=True
        ).encode("utf-8")
    ).hexdigest()

    schema = (
        PROJECT_ROOT / "nimbusdesk" / "storage" / "knowledge.sql"
    ).read_text(encoding="utf-8")

    with psycopg.connect(config.database.url) as conn:
        register_vector(conn)

        with conn.cursor() as cur:
            cur.execute(schema, prepare=False)

            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"knowledge:{namespace}",),
            )

            cur.execute(
                """
                SELECT fingerprint FROM knowledge_index
                WHERE namespace = %s
                """,
                (namespace,),
            )

            existing = cur.fetchone()

            if existing and existing[0] == fingerprint:
                print("Index is already up to date")
                return

            chunks = []

            for doc in documents:
                parts = split_text(
                    doc["text"],
                    config.chunking.chunk_size,
                    config.chunking.overlap,
                )

                for chunk_id, text in enumerate(parts):
                    chunks.append({
                        "document_id": doc["document_id"],
                        "version": str(doc["version"]),
                        "chunk_id": chunk_id,
                        "title": doc["title"],
                        "text": text,
                    })

            vectors = embed_documents([
                f'{chunk["title"]}\n{chunk["text"]}'
                for chunk in chunks
            ])

            cur.execute(
                """
                DELETE FROM knowledge_documents
                WHERE namespace = %s
                """,
                (namespace,),
            )

            cur.executemany(
                """
                INSERT INTO knowledge_documents (
                    namespace, document_id, version,
                    title, text, scope, tenant_id,
                    status, source_kind
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        namespace,
                        doc["document_id"],
                        str(doc["version"]),
                        doc["title"],
                        doc["text"],
                        doc["scope"],
                        doc.get("tenant_id"),
                        doc["status"],
                        doc["source_kind"],
                    )
                    for doc in documents
                ],
            )

            cur.executemany(
                """
                INSERT INTO knowledge_chunks (
                    namespace, document_id, version,
                    chunk_id, text, embedding
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        namespace,
                        chunk["document_id"],
                        chunk["version"],
                        chunk["chunk_id"],
                        chunk["text"],
                        vector,
                    )
                    for chunk, vector in zip(chunks, vectors)
                ],
            )

            cur.execute(
                """
                INSERT INTO knowledge_index (
                    namespace, fingerprint,
                    document_count, chunk_count
                )
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (namespace)
                DO UPDATE SET
                    fingerprint = EXCLUDED.fingerprint,
                    document_count = EXCLUDED.document_count,
                    chunk_count = EXCLUDED.chunk_count
                """,
                (
                    namespace,
                    fingerprint,
                    len(documents),
                    len(chunks),
                ),
            )

    print(f"Documents indexed: {len(documents)}")
    print(f"Chunks indexed: {len(chunks)}")
    print(f"Index version: {fingerprint}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--namespace", default="default")
    parser.add_argument("--data-path", type=Path)
    args = parser.parse_args()

    index_knowledge(args.namespace, args.data_path)
