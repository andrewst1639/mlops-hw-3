"""Rebuild embeddings from active PostgreSQL records without reviving tombstones."""
from nimbusdesk.storage.memory import memory_connection, embedding_key
from nimbusdesk.agent.embeddings import embed_documents


def main():
    with memory_connection() as conn:
        rows=conn.execute('SELECT namespace,memory_id,text,version FROM agent_memory WHERE deleted_at IS NULL AND (expires_at IS NULL OR expires_at>NOW())').fetchall()
    if not rows:
        print('No active memory records');return
    count=0
    for i in range(0,len(rows),32):
        batch=rows[i:i+32];vectors=embed_documents([r['text'] for r in batch])
        with memory_connection() as conn:
            for row,vector in zip(batch,vectors):
                count+=conn.execute('UPDATE agent_memory SET embedding=%s,embedding_key=%s WHERE namespace=%s AND memory_id=%s AND version=%s AND deleted_at IS NULL', (vector,embedding_key(),row['namespace'],row['memory_id'],row['version'])).rowcount
    print(f'Rebuilt active vectors: {count}')

if __name__=='__main__':main()
