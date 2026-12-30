"""SQLite persistence layer for vendors, purchase orders, and full invoice run audit trails."""

import json
import sqlite3
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional
from app.config import DB_PATH


SEED_VENDOR_IDS = ("V-1001", "V-1002", "V-1003", "V-1004", "V-1005")
SEED_PO_NUMBERS = ("PO-1041", "PO-1042", "PO-1045", "PO-1048", "PO-1050")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(force_reset: bool = False) -> None:
    conn = get_connection()
    cur = conn.cursor()

    added_vendors: List[Any] = []
    added_pos: List[Any] = []
    if force_reset:
        # Vendors and POs a user added are kept (with PO balances cleared), so a reset does not undo their setup.
        if cur.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'vendors'").fetchone():
            added_vendors = [tuple(r) for r in cur.execute(
                "SELECT vendor_id, name, tax_id, payment_terms, email, status FROM vendors "
                f"WHERE vendor_id NOT IN ({','.join('?' * len(SEED_VENDOR_IDS))})",
                SEED_VENDOR_IDS,
            ).fetchall()]
            added_pos = [tuple(r) for r in cur.execute(
                "SELECT po_number, vendor_id, vendor_name, po_date, currency, po_total, 0.0, tax_embedded, "
                "CASE status WHEN 'CANCELLED' THEN 'CANCELLED' ELSE 'OPEN' END, line_items_json FROM purchase_orders "
                f"WHERE po_number NOT IN ({','.join('?' * len(SEED_PO_NUMBERS))})",
                SEED_PO_NUMBERS,
            ).fetchall()]
        cur.executescript("""
            DROP TABLE IF EXISTS runs;
            DROP TABLE IF EXISTS purchase_orders;
            DROP TABLE IF EXISTS vendors;
        """)

    cur.executescript("""
        CREATE TABLE IF NOT EXISTS vendors (
            vendor_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            tax_id TEXT NOT NULL,
            payment_terms TEXT NOT NULL,
            email TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ACTIVE'
        );

        CREATE TABLE IF NOT EXISTS purchase_orders (
            po_number TEXT PRIMARY KEY,
            vendor_id TEXT NOT NULL,
            vendor_name TEXT NOT NULL,
            po_date TEXT NOT NULL,
            currency TEXT NOT NULL DEFAULT 'USD',
            po_total REAL NOT NULL,
            prior_invoiced REAL NOT NULL DEFAULT 0.0,
            tax_embedded INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'OPEN',
            line_items_json TEXT NOT NULL,
            FOREIGN KEY (vendor_id) REFERENCES vendors(vendor_id)
        );

        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_path TEXT,
            vendor_name TEXT,
            vendor_id TEXT,
            invoice_number TEXT,
            invoice_date TEXT,
            po_number TEXT,
            total_amount REAL,
            currency TEXT DEFAULT 'USD',
            decision TEXT NOT NULL,
            final_status TEXT NOT NULL,
            risk_score INTEGER DEFAULT 0,
            extraction_engine TEXT,
            overall_confidence REAL DEFAULT 0.0,
            processing_time_ms INTEGER DEFAULT 0,
            is_scanned INTEGER DEFAULT 0,
            extracted_json TEXT,
            matching_json TEXT,
            rules_json TEXT,
            decision_json TEXT,
            stage_timings_json TEXT,
            human_override_json TEXT,
            is_seeded INTEGER DEFAULT 0
        );
    """)
    conn.commit()

    cur.execute("SELECT COUNT(*) as cnt FROM vendors")
    if cur.fetchone()["cnt"] == 0:
        _seed_master_data(conn)
    if added_vendors:
        cur.executemany(
            "INSERT INTO vendors (vendor_id, name, tax_id, payment_terms, email, status) VALUES (?, ?, ?, ?, ?, ?)",
            added_vendors,
        )
        conn.commit()
    if added_pos:
        cur.executemany("INSERT INTO purchase_orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", added_pos)
        conn.commit()

    conn.close()


def _seed_master_data(conn: sqlite3.Connection) -> None:
    cur = conn.cursor()

    vendors = [
        ("V-1001", "CloudScale Infrastructure Inc.", "US-84-2910482", "Net 30", "billing@cloudscale.io", "ACTIVE"),
        ("V-1002", "Apex Logistics Group LLC", "US-47-8821093", "Net 30", "ar@apexlogistics.com", "ACTIVE"),
        ("V-1003", "Vanguard Office Solutions", "US-91-3340912", "Net 45", "invoices@vanguardoffice.com", "ACTIVE"),
        ("V-1004", "Meridian Data Systems Corp.", "US-62-5519204", "Net 30", "finance@meridiandata.io", "ACTIVE"),
        ("V-1005", "Summit Cloud Security Ltd.", "US-33-7782190", "Net 30", "ap-desk@summitsec.io", "ACTIVE"),
    ]
    cur.executemany(
        "INSERT INTO vendors (vendor_id, name, tax_id, payment_terms, email, status) VALUES (?, ?, ?, ?, ?, ?)",
        vendors,
    )

    purchase_orders = [
        (
            "PO-1041", "V-1001", "CloudScale Infrastructure Inc.", "2026-12-01", "USD",
            12420.00, 0.00, 0, "OPEN",
            json.dumps([
                {"description": "Dedicated GPU Compute Cluster (A100 Node - Monthly)", "quantity": 4, "unit_price": 2250.00, "amount": 9000.00},
                {"description": "Managed Object Storage (50 TB Tier)", "quantity": 1, "unit_price": 1500.00, "amount": 1500.00},
                {"description": "Enterprise Support & 99.99% SLA", "quantity": 1, "unit_price": 1000.00, "amount": 1000.00},
            ]),
        ),
        (
            "PO-1042", "V-1002", "Apex Logistics Group LLC", "2026-11-20", "USD",
            10000.00, 6500.00, 1, "PARTIALLY_INVOICED",
            json.dumps([
                {"description": "Regional Cold-Chain Freight Delivery (Phase 1 & 2)", "quantity": 10, "unit_price": 1000.00, "amount": 10000.00},
            ]),
        ),
        (
            "PO-1045", "V-1003", "Vanguard Office Solutions", "2026-12-05", "USD",
            7500.00, 0.00, 1, "OPEN",
            json.dumps([
                {"description": "ErgoPro Standing Desk Workstation", "quantity": 10, "unit_price": 620.00, "amount": 6200.00},
                {"description": "Dual-Monitor Articulating Arm Kit", "quantity": 10, "unit_price": 130.00, "amount": 1300.00},
            ]),
        ),
        (
            "PO-1048", "V-1004", "Meridian Data Systems Corp.", "2026-12-02", "USD",
            9700.00, 4850.00, 1, "PARTIALLY_INVOICED",
            json.dumps([
                {"description": "Annual Data Warehouse Connector License (Q4 Batch)", "quantity": 2, "unit_price": 4850.00, "amount": 9700.00},
            ]),
        ),
        (
            "PO-1050", "V-1005", "Summit Cloud Security Ltd.", "2026-11-15", "USD",
            5400.00, 5400.00, 1, "CLOSED",
            json.dumps([
                {"description": "SOC2 Continuous Penetration Testing Suite", "quantity": 1, "unit_price": 5400.00, "amount": 5400.00},
            ]),
        ),
    ]
    cur.executemany(
        """INSERT INTO purchase_orders
           (po_number, vendor_id, vendor_name, po_date, currency, po_total, prior_invoiced, tax_embedded, status, line_items_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        purchase_orders,
    )

    now = datetime.utcnow()
    seeded_runs = [
        (
            "RUN-SEED-001",
            (now - timedelta(days=8)).isoformat(timespec="seconds") + "Z",
            "historical_apex_phase1.pdf",
            None,
            "Apex Logistics Group LLC",
            "V-1002",
            "INV-APX-4401",
            (now - timedelta(days=8)).strftime("%Y-%m-%d"),
            "PO-1042",
            6500.00,
            "USD",
            "AUTO_APPROVED",
            "AUTO_APPROVED",
            4,
            "gemini-2.5-flash",
            0.98,
            1420,
            0,
            json.dumps({
                "vendor_name": "Apex Logistics Group LLC",
                "invoice_number": "INV-APX-4401",
                "invoice_date": (now - timedelta(days=8)).strftime("%Y-%m-%d"),
                "po_number": "PO-1042",
                "subtotal": 6500.00,
                "tax_amount": 0.0,
                "total_amount": 6500.00,
                "currency": "USD",
                "line_items": [{"description": "Regional Cold-Chain Freight Delivery (Phase 1)", "quantity": 6.5, "unit_price": 1000.00, "amount": 6500.00}],
                "overall_confidence": 0.98,
            }),
            json.dumps({
                "vendor": {"matched": True, "vendor_id": "V-1002", "canonical_name": "Apex Logistics Group LLC", "status": "ACTIVE", "similarity_score": 1.0, "match_method": "exact"},
                "po": {"matched": True, "po_number": "PO-1042", "match_method": "explicit", "match_confidence": 1.0, "po_total": 10000.00, "prior_invoiced": 0.0, "remaining_before": 10000.00},
            }),
            json.dumps([
                {"rule_id": "R1_VENDOR", "rule_name": "Approved Vendor Check", "status": "PASS", "severity": "INFO", "summary": "Matched active vendor Apex Logistics Group LLC (V-1002)."},
                {"rule_id": "R2_FIELDS", "rule_name": "Mandatory Fields Check", "status": "PASS", "severity": "INFO", "summary": "All required invoice fields present."},
                {"rule_id": "R3_DUPLICATE", "rule_name": "Duplicate & Near-Duplicate Check", "status": "PASS", "severity": "INFO", "summary": "No duplicate or near-duplicate invoices found."},
                {"rule_id": "R4_PO_MATCH", "rule_name": "Purchase Order Match", "status": "PASS", "severity": "INFO", "summary": "Explicitly matched PO-1042 ($10,000.00 ceiling)."},
                {"rule_id": "R5_ARITHMETIC", "rule_name": "Arithmetic & Tax Integrity", "status": "PASS", "severity": "INFO", "summary": "Line items + tax exactly match $6,500.00."},
                {"rule_id": "R6_TOLERANCE", "rule_name": "PO Balance & Tolerance Check", "status": "PASS", "severity": "INFO", "summary": "Partial billing within PO ceiling ($6,500.00 / $10,000.00 = 65.0%)."},
            ]),
            json.dumps({
                "decision": "AUTO_APPROVED",
                "headline": "Auto-Approved — Partial PO Milestone Within Budget",
                "plain_english_reasoning": "Apex Logistics Group LLC is an approved vendor and invoice INV-APX-4401 ($6,500.00) cleanly bills 65% of PO-1042 ($10,000.00). Remaining PO balance updated to $3,500.00.",
                "recommended_action": "Scheduled for Net 30 ACH batch payment.",
                "risk_score": 4,
            }),
            json.dumps({"stage_1_ms": 820, "stage_2_ms": 140, "stage_3_ms": 95, "stage_4_ms": 210, "stage_5_ms": 155}),
            None,
            1,
        ),
        (
            "RUN-SEED-002",
            (now - timedelta(days=4)).isoformat(timespec="seconds") + "Z",
            "historical_meridian_inv882.pdf",
            None,
            "Meridian Data Systems Corp.",
            "V-1004",
            "INV-882",
            (now - timedelta(days=4)).strftime("%Y-%m-%d"),
            "PO-1048",
            4850.00,
            "USD",
            "AUTO_APPROVED",
            "AUTO_APPROVED",
            3,
            "gemini-2.5-flash",
            0.99,
            1310,
            0,
            json.dumps({
                "vendor_name": "Meridian Data Systems Corp.",
                "invoice_number": "INV-882",
                "invoice_date": (now - timedelta(days=4)).strftime("%Y-%m-%d"),
                "po_number": "PO-1048",
                "subtotal": 4850.00,
                "tax_amount": 0.0,
                "total_amount": 4850.00,
                "currency": "USD",
                "line_items": [{"description": "Annual Data Warehouse Connector License (Q4 Batch)", "quantity": 1, "unit_price": 4850.00, "amount": 4850.00}],
                "overall_confidence": 0.99,
            }),
            json.dumps({
                "vendor": {"matched": True, "vendor_id": "V-1004", "canonical_name": "Meridian Data Systems Corp.", "status": "ACTIVE", "similarity_score": 1.0, "match_method": "exact"},
                "po": {"matched": True, "po_number": "PO-1048", "match_method": "explicit", "match_confidence": 1.0, "po_total": 9700.00, "prior_invoiced": 0.0, "remaining_before": 9700.00},
            }),
            json.dumps([
                {"rule_id": "R1_VENDOR", "rule_name": "Approved Vendor Check", "status": "PASS", "severity": "INFO", "summary": "Matched active vendor Meridian Data Systems Corp. (V-1004)."},
                {"rule_id": "R2_FIELDS", "rule_name": "Mandatory Fields Check", "status": "PASS", "severity": "INFO", "summary": "All required invoice fields present."},
                {"rule_id": "R3_DUPLICATE", "rule_name": "Duplicate & Near-Duplicate Check", "status": "PASS", "severity": "INFO", "summary": "No duplicate invoices found."},
                {"rule_id": "R4_PO_MATCH", "rule_name": "Purchase Order Match", "status": "PASS", "severity": "INFO", "summary": "Explicitly matched PO-1048 ($9,700.00 ceiling)."},
                {"rule_id": "R5_ARITHMETIC", "rule_name": "Arithmetic & Tax Integrity", "status": "PASS", "severity": "INFO", "summary": "Line items exactly match $4,850.00."},
                {"rule_id": "R6_TOLERANCE", "rule_name": "PO Balance & Tolerance Check", "status": "PASS", "severity": "INFO", "summary": "Within PO ceiling ($4,850.00 / $9,700.00 = 50.0%)."},
            ]),
            json.dumps({
                "decision": "AUTO_APPROVED",
                "headline": "Auto-Approved — Clean PO Match",
                "plain_english_reasoning": "Meridian Data Systems Corp. invoice INV-882 ($4,850.00) matched PO-1048 with zero discrepancy and passed all six compliance checks.",
                "recommended_action": "Scheduled for Net 30 payment.",
                "risk_score": 3,
            }),
            json.dumps({"stage_1_ms": 790, "stage_2_ms": 110, "stage_3_ms": 85, "stage_4_ms": 195, "stage_5_ms": 130}),
            None,
            1,
        ),
        (
            "RUN-SEED-003",
            (now - timedelta(days=12)).isoformat(timespec="seconds") + "Z",
            "historical_summit_soc2.pdf",
            None,
            "Summit Cloud Security Ltd.",
            "V-1005",
            "INV-SUM-9012",
            (now - timedelta(days=12)).strftime("%Y-%m-%d"),
            "PO-1050",
            5400.00,
            "USD",
            "AUTO_APPROVED",
            "AUTO_APPROVED",
            2,
            "gemini-2.5-flash",
            0.99,
            1280,
            0,
            json.dumps({
                "vendor_name": "Summit Cloud Security Ltd.",
                "invoice_number": "INV-SUM-9012",
                "invoice_date": (now - timedelta(days=12)).strftime("%Y-%m-%d"),
                "po_number": "PO-1050",
                "subtotal": 5400.00,
                "tax_amount": 0.0,
                "total_amount": 5400.00,
                "currency": "USD",
                "line_items": [{"description": "SOC2 Continuous Penetration Testing Suite", "quantity": 1, "unit_price": 5400.00, "amount": 5400.00}],
                "overall_confidence": 0.99,
            }),
            json.dumps({
                "vendor": {"matched": True, "vendor_id": "V-1005", "canonical_name": "Summit Cloud Security Ltd.", "status": "ACTIVE", "similarity_score": 1.0, "match_method": "exact"},
                "po": {"matched": True, "po_number": "PO-1050", "match_method": "explicit", "match_confidence": 1.0, "po_total": 5400.00, "prior_invoiced": 0.0, "remaining_before": 5400.00},
            }),
            json.dumps([
                {"rule_id": "R1_VENDOR", "rule_name": "Approved Vendor Check", "status": "PASS", "severity": "INFO", "summary": "Matched active vendor Summit Cloud Security Ltd. (V-1005)."},
                {"rule_id": "R2_FIELDS", "rule_name": "Mandatory Fields Check", "status": "PASS", "severity": "INFO", "summary": "All required invoice fields present."},
                {"rule_id": "R3_DUPLICATE", "rule_name": "Duplicate & Near-Duplicate Check", "status": "PASS", "severity": "INFO", "summary": "No duplicate invoices found."},
                {"rule_id": "R4_PO_MATCH", "rule_name": "Purchase Order Match", "status": "PASS", "severity": "INFO", "summary": "Explicitly matched PO-1050 ($5,400.00 ceiling)."},
                {"rule_id": "R5_ARITHMETIC", "rule_name": "Arithmetic & Tax Integrity", "status": "PASS", "severity": "INFO", "summary": "Line items exactly match $5,400.00."},
                {"rule_id": "R6_TOLERANCE", "rule_name": "PO Balance & Tolerance Check", "status": "PASS", "severity": "INFO", "summary": "Exact 100% match to PO-1050 ($5,400.00)."},
            ]),
            json.dumps({
                "decision": "AUTO_APPROVED",
                "headline": "Auto-Approved — Exact PO Fulfillment",
                "plain_english_reasoning": "Summit Cloud Security Ltd. invoice INV-SUM-9012 ($5,400.00) matched PO-1050 exactly. PO-1050 is now fully fulfilled and closed.",
                "recommended_action": "Payment released; PO-1050 marked CLOSED.",
                "risk_score": 2,
            }),
            json.dumps({"stage_1_ms": 750, "stage_2_ms": 115, "stage_3_ms": 80, "stage_4_ms": 205, "stage_5_ms": 130}),
            None,
            1,
        ),
    ]

    cur.executemany(
        """INSERT INTO runs (
            run_id, created_at, filename, file_path, vendor_name, vendor_id,
            invoice_number, invoice_date, po_number, total_amount, currency,
            decision, final_status, risk_score, extraction_engine, overall_confidence,
            processing_time_ms, is_scanned, extracted_json, matching_json, rules_json,
            decision_json, stage_timings_json, human_override_json, is_seeded
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        seeded_runs,
    )
    conn.commit()


def list_vendors() -> List[Dict[str, Any]]:
    conn = get_connection()
    rows = conn.execute("SELECT * FROM vendors ORDER BY vendor_id").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_vendor(vendor_id: str) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    row = conn.execute("SELECT * FROM vendors WHERE vendor_id = ?", (vendor_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def add_vendor(name: str, tax_id: str, payment_terms: str, email: str) -> Dict[str, Any]:
    conn = get_connection()
    last = conn.execute("SELECT MAX(CAST(SUBSTR(vendor_id, 3) AS INTEGER)) AS n FROM vendors").fetchone()["n"]
    vendor_id = f"V-{(last or 1000) + 1}"
    conn.execute(
        "INSERT INTO vendors (vendor_id, name, tax_id, payment_terms, email, status) VALUES (?, ?, ?, ?, ?, 'ACTIVE')",
        (vendor_id, name, tax_id, payment_terms, email),
    )
    conn.commit()
    conn.close()
    return get_vendor(vendor_id)


def set_vendor_status(vendor_id: str, status: str) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    conn.execute("UPDATE vendors SET status = ? WHERE vendor_id = ?", (status, vendor_id))
    conn.commit()
    conn.close()
    return get_vendor(vendor_id)


def list_purchase_orders() -> List[Dict[str, Any]]:
    conn = get_connection()
    rows = conn.execute("SELECT * FROM purchase_orders ORDER BY po_number").fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        d["line_items"] = json.loads(d.pop("line_items_json"))
        d["remaining_balance"] = round(max(0.0, d["po_total"] - d["prior_invoiced"]), 2)
        d["utilization_pct"] = round((d["prior_invoiced"] / d["po_total"]) * 100.0, 1) if d["po_total"] else 0.0
        result.append(d)
    return result


def get_purchase_order(po_number: str) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    row = conn.execute("SELECT * FROM purchase_orders WHERE UPPER(po_number) = UPPER(?)", (po_number,)).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    d["line_items"] = json.loads(d.pop("line_items_json"))
    d["remaining_balance"] = round(max(0.0, d["po_total"] - d["prior_invoiced"]), 2)
    return d


def add_purchase_order(
    po_number: Optional[str], vendor: Dict[str, Any], currency: str, po_total: float, line_items: List[Dict[str, Any]]
) -> Dict[str, Any]:
    conn = get_connection()
    if not po_number:
        last = conn.execute("SELECT MAX(CAST(SUBSTR(po_number, 4) AS INTEGER)) AS n FROM purchase_orders").fetchone()["n"]
        po_number = f"PO-{(last or 1000) + 1}"
    conn.execute(
        """INSERT INTO purchase_orders
           (po_number, vendor_id, vendor_name, po_date, currency, po_total, prior_invoiced, tax_embedded, status, line_items_json)
           VALUES (?, ?, ?, ?, ?, ?, 0.0, 0, 'OPEN', ?)""",
        (po_number, vendor["vendor_id"], vendor["name"], datetime.utcnow().strftime("%Y-%m-%d"), currency, po_total, json.dumps(line_items)),
    )
    conn.commit()
    conn.close()
    return get_purchase_order(po_number)


def cancel_purchase_order(po_number: str) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    conn.execute(
        "UPDATE purchase_orders SET status = 'CANCELLED' WHERE po_number = ? AND prior_invoiced = 0", (po_number,)
    )
    conn.commit()
    conn.close()
    return get_purchase_order(po_number)


def update_po_invoiced_amount(po_number: str, added_amount: float) -> None:
    conn = get_connection()
    row = conn.execute("SELECT po_total, prior_invoiced FROM purchase_orders WHERE po_number = ?", (po_number,)).fetchone()
    if row:
        new_invoiced = round(row["prior_invoiced"] + added_amount, 2)
        if new_invoiced >= row["po_total"] - 0.01:
            new_status = "CLOSED"
        elif new_invoiced > 0:
            new_status = "PARTIALLY_INVOICED"
        else:
            new_status = "OPEN"
        conn.execute(
            "UPDATE purchase_orders SET prior_invoiced = ?, status = ? WHERE po_number = ?",
            (new_invoiced, new_status, po_number),
        )
        conn.commit()
    conn.close()


def list_runs(status_filter: Optional[str] = None, search: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = get_connection()
    query = "SELECT * FROM runs WHERE 1=1"
    params: List[Any] = []
    if status_filter and status_filter != "ALL":
        query += " AND final_status = ?"
        params.append(status_filter)
    if search:
        like = f"%{search}%"
        query += " AND (vendor_name LIKE ? OR invoice_number LIKE ? OR po_number LIKE ? OR filename LIKE ?)"
        params.extend([like, like, like, like])
    query += " ORDER BY created_at DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [_deserialize_run(dict(r)) for r in rows]


def get_run(run_id: str) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    conn.close()
    return _deserialize_run(dict(row)) if row else None


def save_run(record: Dict[str, Any]) -> None:
    conn = get_connection()
    conn.execute(
        """INSERT INTO runs (
            run_id, created_at, filename, file_path, vendor_name, vendor_id,
            invoice_number, invoice_date, po_number, total_amount, currency,
            decision, final_status, risk_score, extraction_engine, overall_confidence,
            processing_time_ms, is_scanned, extracted_json, matching_json, rules_json,
            decision_json, stage_timings_json, human_override_json, is_seeded
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            record["run_id"],
            record["created_at"],
            record["filename"],
            record.get("file_path"),
            record.get("vendor_name"),
            record.get("vendor_id"),
            record.get("invoice_number"),
            record.get("invoice_date"),
            record.get("po_number"),
            record.get("total_amount"),
            record.get("currency", "USD"),
            record["decision"],
            record["final_status"],
            record.get("risk_score", 0),
            record.get("extraction_engine"),
            record.get("overall_confidence", 0.0),
            record.get("processing_time_ms", 0),
            1 if record.get("is_scanned") else 0,
            json.dumps(record.get("extracted", {})),
            json.dumps(record.get("matching", {})),
            json.dumps(record.get("rules", [])),
            json.dumps(record.get("decision_detail", {})),
            json.dumps(record.get("stage_timings", {})),
            json.dumps(record["human_override"]) if record.get("human_override") else None,
            0,
        ),
    )
    conn.commit()
    conn.close()


def apply_human_override(run_id: str, action: str, reviewer_name: str, note: str) -> Optional[Dict[str, Any]]:
    run = get_run(run_id)
    if not run:
        return None
    override = {
        "action": action,
        "reviewer_name": reviewer_name,
        "note": note,
        "timestamp": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }
    conn = get_connection()
    conn.execute(
        "UPDATE runs SET final_status = ?, human_override_json = ? WHERE run_id = ?",
        (action, json.dumps(override), run_id),
    )
    conn.commit()
    conn.close()

    if action == "APPROVED_BY_HUMAN" and run["final_status"] not in ("AUTO_APPROVED", "APPROVED_BY_HUMAN"):
        po_num = run.get("po_number")
        amt = run.get("total_amount") or 0.0
        # Only charge a PO the invoice validly matched, not one it merely cited.
        po_was_matched = run["matching"].get("po", {}).get("matched")
        po = get_purchase_order(po_num) if po_num and po_was_matched else None
        if po and amt > 0 and po["currency"] == (run.get("currency") or "USD"):
            update_po_invoiced_amount(po_num, amt)

    return get_run(run_id)


def get_dashboard_metrics() -> Dict[str, Any]:
    runs = list_runs()
    total = len(runs)
    auto_approved = sum(1 for r in runs if r["decision"] == "AUTO_APPROVED")
    flagged = sum(1 for r in runs if r["decision"] == "FLAGGED_FOR_REVIEW")
    rejected = sum(1 for r in runs if r["decision"] == "REJECTED")
    # Amounts in different currencies are never added together.
    value_protected: Dict[str, float] = {}
    total_value: Dict[str, float] = {}
    for r in runs:
        code = r.get("currency") or "USD"
        amount = r.get("total_amount") or 0.0
        total_value[code] = round(total_value.get(code, 0.0) + amount, 2)
        if r["decision"] in ("FLAGGED_FOR_REVIEW", "REJECTED"):
            value_protected[code] = round(value_protected.get(code, 0.0) + amount, 2)
    avg_ms = int(sum(r.get("processing_time_ms", 0) for r in runs) / total) if total else 0
    return {
        "total_processed": total,
        "auto_approved_count": auto_approved,
        "flagged_count": flagged,
        "rejected_count": rejected,
        "auto_approval_rate_pct": round((auto_approved / total) * 100.0, 1) if total else 0.0,
        "value_protected_by_currency": value_protected,
        "total_value_processed_by_currency": total_value,
        "avg_processing_ms": avg_ms,
    }


def _deserialize_run(d: Dict[str, Any]) -> Dict[str, Any]:
    d["extracted"] = json.loads(d.pop("extracted_json") or "{}")
    d["matching"] = json.loads(d.pop("matching_json") or "{}")
    d["rules"] = json.loads(d.pop("rules_json") or "[]")
    d["decision_detail"] = json.loads(d.pop("decision_json") or "{}")
    d["stage_timings"] = json.loads(d.pop("stage_timings_json") or "{}")
    raw_override = d.pop("human_override_json", None)
    d["human_override"] = json.loads(raw_override) if raw_override else None
    d["is_scanned"] = bool(d.get("is_scanned"))
    d["is_seeded"] = bool(d.get("is_seeded"))
    return d
