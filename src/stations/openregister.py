"""OpenRegister API client with a permanent local cache of raw responses.

Register data costs credits (500 per 30 days on the free plan), so every successful
response body is stored as-is under `cache/openregister/` and reused forever.
`stations clean` never touches this folder (CLAUDE.md, rule 4 exception).
"""

import datetime
import hashlib
import re
from collections.abc import Callable
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_URL = "https://api.openregister.de/v1"
CACHE_DIR = Path(__file__).resolve().parents[2] / "cache" / "openregister"


class OpenRegisterError(Exception):
    """Non-200 answer from OpenRegister."""


def _urllib_get(url: str, headers: dict) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


class OpenRegister:
    """Search companies and read financials; each paid answer is fetched once."""

    def __init__(self, key: str, cache_dir: Path = CACHE_DIR, http=_urllib_get):
        self._headers = {"Authorization": f"Bearer {key}"}
        self.cache_dir = cache_dir
        self._http = http
        self.paid_calls = 0

    def search(self, name: str) -> list[dict]:
        """Simple company search (1 credit when not cached)."""
        digest = hashlib.sha256(name.strip().lower().encode()).hexdigest()[:16]
        return self._get("search", digest, "/autocomplete/company", {"query": name})["results"]

    def financials(self, company_id: str) -> dict:
        """Annual report figures of one company (10 credits when not cached)."""
        return self._get("financials", company_id, f"/company/{urllib.parse.quote(company_id)}/financials")

    def _get(self, kind: str, key: str, path: str, params: dict | None = None) -> dict:
        file = self.cache_dir / kind / f"{key}.json"
        if file.exists():
            return json.loads(file.read_bytes())
        url = BASE_URL + path + ("?" + urllib.parse.urlencode(params) if params else "")
        status, body = self._http(url, self._headers)
        self.paid_calls += 1
        if status != 200:
            raise OpenRegisterError(f"HTTP {status} for {path}")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(body)
        return json.loads(body)


LEGAL_FORMS = {"gmbh": "GmbH", "ug": "UG (haftungsbeschränkt)", "ag": "AG", "kg": "KG", "ohg": "OHG", "gmbh_co_kg": "GmbH & Co. KG"}


def _norm(text: str) -> str:
    return " ".join("".join(c if c.isalnum() else " " for c in text.casefold()).split())


def match_company(results: list[dict], name: str, addresses: list[str]) -> dict | None:
    """The register entry with the same name, or failing that one at a postcode of our addresses."""
    postcodes = {code for address in addresses for code in re.findall(r"\b\d{5}\b", address or "")}
    same = [r for r in results if _norm(r.get("name", "")) == _norm(name)]
    local = [r for r in results if (r.get("address") or {}).get("postal_code") in postcodes]
    return (same or local or [None])[0]


def latest_employees(financials: dict) -> tuple[int, str, str] | None:
    """(employees, report end date, published date) of the newest annual report that states a number."""
    published = {r.get("report_end_date"): r.get("published_at", "") for r in financials.get("reports", [])}
    for item in sorted(financials.get("indicators", []), key=lambda i: i.get("date", ""), reverse=True):
        if isinstance(item.get("employees"), int):
            return item["employees"], item["date"], published.get(item["date"], "")
    return None


def company_facts(client: OpenRegister, name: str, addresses: list[str]) -> dict:
    """Station-row fields from the register for one company; empty if no entry matches."""
    entry = match_company(client.search(name), name, addresses)
    if entry is None:
        return {}
    source = f"OpenRegister {entry['company_id']}"
    form = LEGAL_FORMS.get(entry.get("legal_form", ""), entry.get("legal_form", ""))
    facts = {"legal_form": form, "legal_form_src": source, "legal_form_quote": f'"legal_form": "{entry.get("legal_form", "")}"',
             "register_entry": f"{entry['register_type']} {entry['register_number']}, Amtsgericht {entry['register_court']}",
             "register_entry_src": source,
             "register_entry_quote": f'"register_court": "{entry["register_court"]}", "register_number": "{entry["register_number"]}"'}
    staff = latest_employees(client.financials(entry["company_id"]))
    if staff:
        count, date, published = staff
        facts.update(employees=str(count), employees_basis="register_report", employees_confidence="high",
                     employees_src=f"{source} annual report {date}",
                     employees_note=f"{count} employees in the annual report for {date}"
                                    + (f" (published {published})" if published else "") + "; official register filing.")
    return facts


MAX_REPORT_AGE_YEARS = 3


def register_choice(row: dict, facts: dict, today: datetime.date | None = None) -> dict:
    """Fields to write: the register count replaces the website's unless the report is old or the site states a number."""
    staff = {k: v for k, v in facts.items() if k.startswith("employees")}
    chosen = {k: v for k, v in facts.items() if not k.startswith("employees")}
    if not staff:
        return chosen
    year = int(staff["employees_src"].rsplit(" ", 1)[-1][:4])
    old = (today or datetime.date.today()).year - year > MAX_REPORT_AGE_YEARS
    site = row.get("employees")
    if site and (old or row.get("employees_basis") == "stated_number"):
        why = "the report is older than 3 years" if old else "the website states its own number"
        chosen["notes"] = (row.get("notes", "") + f"\nRegister: {staff['employees_note']} Website value kept: {why}.").strip()
        return chosen
    if site and site != staff["employees"]:
        chosen["notes"] = (row.get("notes", "") + f"\nWebsite named at least {site} people "
                           f"({row.get('employees_basis', '')}); the register report is used.").strip()
    return chosen | staff


def apply(rows: list[dict], client: OpenRegister, needs: Callable[[str], bool]) -> list[dict]:
    """Add register facts to every station row of companies with a registered legal form; print what happened."""
    companies: dict[str, list[dict]] = {}
    for row in rows:
        if row["row_type"] == "station" and needs(row.get("company_name", "")) and not row.get("register_entry"):
            companies.setdefault(row["company_id"], []).append(row)
    for company_rows in companies.values():
        name = company_rows[0]["company_name"]
        try:
            facts = company_facts(client, name, [row.get("address", "") for row in company_rows])
        except (OpenRegisterError, OSError, ValueError, KeyError) as error:
            print(f"OpenRegister {name}: {error}")
            continue
        if not facts:
            print(f"OpenRegister {name}: no matching register entry")
            continue
        for row in company_rows:
            row.update(register_choice(row, facts))
        print(f"OpenRegister {name}: {facts['register_entry']}; employees {facts.get('employees', 'not stated')}")
    return rows
