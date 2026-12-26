from app.db import get_connection, init_db

DEMO_ROWS = [
    ("AWB_DEMO_EN", "NDR_D1", "DemoBrand", "ADDR_ERR", "en", "CONV_DEMO_EN", 0, 0),
    ("AWB_DEMO_TA", "NDR_D2", "DemoBrand", "NO_ANS", "ta", "CONV_DEMO_TA", 0, 0),
    ("AWB_DEMO_HO", "NDR_D3", "DemoBrand", "CUST_UNAVAIL", "en", "CONV_DEMO_HO", 0, 1),
]

def seed() -> None:
    init_db()
    with get_connection() as conn:
        for awb, ndr_id, brand, reason, lang, conv_id, opted_out, takeover in DEMO_ROWS:
            conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
            conn.execute("DELETE FROM timeline_events WHERE awb = ?", (awb,))
            conn.execute("DELETE FROM tms_write_attempts WHERE awb = ?", (awb,))
            conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
            conn.execute("DELETE FROM shipments WHERE awb = ?", (awb,))
            conn.execute(
                """INSERT INTO shipments
                   (awb, ndr_id, brand, reason_code, status, customer_lang, opted_out, human_takeover, updated_at)
                   VALUES (?, ?, ?, ?, 'open', ?, ?, ?, datetime('now'))""",
                (awb, ndr_id, brand, reason, lang, opted_out, takeover),
            )
            conn.execute(
                """INSERT INTO conversations
                   (id, awb, tms_api_key, state, created_at, updated_at)
                   VALUES (?, ?, 'demo-tms-key', 'active', datetime('now'), datetime('now'))""",
                (conv_id, awb),
            )
    print("demo seeded:", [r[0] for r in DEMO_ROWS])

if __name__ == "__main__":
    seed()
