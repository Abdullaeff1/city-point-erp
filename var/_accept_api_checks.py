"""Replay, concurrency, negatives, outage helpers for accept run. No secrets printed."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SEC = json.loads(Path(__file__).with_name("_accept_secrets.json").read_text(encoding="utf-8"))
TOKEN = SEC["TOKEN"]
ERP = "http://127.0.0.1:3012/api/v1/integrations/website-leads/"
OUT = Path(__file__).with_name("_accept_api_result.json")


def payload(site_id: str, **req_over):
    requirement = {
        "companyName": "Sintetik Qəbul MMC",
        "industry": "Fintech",
        "teamSize": "size_6_15",
        "areaRange": "area_70_150",
        "moveInWindow": "in_1_3_months",
        "priorities": ["parking", "meeting_room"],
        "otherRequirement": "Yüksək sürətli optik internet və ayrıca arxiv otağı lazımdır.",
    }
    requirement.update(req_over)
    return {
        "schema_version": "1.0",
        "source_system": "citypoint_web",
        "lead_id": site_id,
        "intent": "office_inquiry",
        "contact": {
            "fullName": "Rəşad Əliyev (Sınaq)",
            "phone": "+994505551234",
            "email": "rashad.accept@example.test",
            "preferredChannel": "whatsapp",
        },
        "requirement": requirement,
        "viewing": {
            "preference": "Həftə içi günorta saatları uyğundur",
            "requestedDate": "2026-12-12",
            "requestedTimeFrom": "11:30",
            "requestedTimeTo": "",
        },
    }


def post(site_id: str, *, token: str | None = TOKEN, idem: str | None = None, body=None):
    data = json.dumps(body or payload(site_id)).encode()
    headers = {
        "Content-Type": "application/json",
        "Idempotency-Key": idem if idem is not None else f"citypoint:v1:lead:{site_id}",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(ERP, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw[:200]}
        return e.code, parsed


def main():
    results = {}
    # Replay original website lead id
    site = "lead_e225d8f1-24ec-429c-ad0b-84f468a33b43"
    results["replay"] = post(site)

    # Concurrent first delivery with genuine lead_ format + bare of same uuid
    bare = str(uuid.uuid4())
    ids = [f"lead_{bare}", bare]
    barrier = threading.Barrier(2)

    def one(sid):
        barrier.wait()
        return post(sid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        conc = list(pool.map(one, ids))
    results["concurrent"] = {"ids": ids, "outcomes": conc}

    # Negatives
    results["no_auth"] = post(f"lead_{uuid.uuid4()}", token=None)
    results["bad_auth"] = post(f"lead_{uuid.uuid4()}", token="x" * 40)
    results["bad_id"] = post("not-a-uuid")
    results["mismatch_idem"] = post(
        f"lead_{uuid.uuid4()}",
        idem="citypoint:v1:lead:lead_00000000-0000-0000-0000-000000000000",
    )

    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("WROTE", OUT.name)


if __name__ == "__main__":
    main()
