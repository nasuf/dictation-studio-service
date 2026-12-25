"""Storage of the safety checks (Postgres, see migrations/018_waffo.sql)."""
from core import db

# A cleared text isn't checked again for this long
CLEARED_FOR = "interval '7 days'"


def cleared(hashes: list[str]) -> dict[str, str]:
    """{prompt_hash: request_id} of the texts cleared lately."""
    with db.connection() as conn:
        rows = conn.execute(f"""select distinct on (prompt_hash) prompt_hash, request_id from ai.prompt_checks
                                where prompt_hash = any(%s) and action = 'allow' and created_at > now() - {CLEARED_FOR}
                                order by prompt_hash, created_at desc""", (hashes,)).fetchall()
    return {r['prompt_hash']: r['request_id'] for r in rows}


def record_checks(email: str, kind: str, hashes: list[str], request_id: str, action: str, reason: str | None) -> None:
    with db.connection() as conn:
        conn.execute("""insert into ai.prompt_checks (email, kind, prompt_hash, request_id, action, reason_code)
                        select %s, %s, h, %s, %s, %s from unnest(%s::text[]) as h""",
                     (email, kind, request_id, action, reason, hashes))


def record_generation(email: str, kind: str, reference: str, request_ids: list[str]) -> None:
    with db.connection() as conn:
        conn.execute("""insert into ai.checked_generations (email, kind, reference, request_ids)
                        values (%s, %s, %s, %s)""", (email, kind, reference, request_ids))
