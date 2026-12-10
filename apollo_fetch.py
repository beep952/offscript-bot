import os
from datetime import date
import httpx

DEFAULT_TZ = {
    "United States": "America/New_York",
    "Canada": "America/Toronto",
    "United Kingdom": "Europe/London",
    "Germany": "Europe/Berlin",
    "France": "Europe/Paris",
    "Netherlands": "Europe/Amsterdam",
    "Ireland": "Europe/Dublin",
    "Sweden": "Europe/Stockholm",
}

ISO_COUNTRY = {
    "United States": "US",
    "Canada": "CA",
    "United Kingdom": "GB",
    "Germany": "DE",
    "France": "FR",
    "Netherlands": "NL",
    "Ireland": "IE",
    "Sweden": "SE",
}

def search_candidates(limit=80):
    key = os.environ["APOLLO_KEY"]
    params = [
        ("person_titles[]", "CEO"),
        ("person_titles[]", "Founder"),
        ("person_titles[]", "Co-Founder"),
        ("person_seniorities[]", "founder"),
        ("person_seniorities[]", "c_suite"),
        ("organization_num_employees_ranges[]", "11,50"),
        ("organization_num_employees_ranges[]", "51,200"),
        ("organization_locations[]", "United States"),
        ("organization_locations[]", "Canada"),
        ("organization_locations[]", "United Kingdom"),
        ("organization_locations[]", "Germany"),
        ("organization_locations[]", "Netherlands"),
        ("q_organization_keyword_tags[]", "B2B"),
        ("q_organization_keyword_tags[]", "SaaS"),
        ("organization_num_jobs_range[min]", "1"),
        ("per_page", str(min(limit, 100))),
        ("page", "1"),
    ]
    r = httpx.post(
        "https://api.apollo.io/api/v1/mixed_people/api_search",
        headers={"X-Api-Key": key, "Content-Type": "application/json"},
        params=params,
        timeout=30,
    )
    r.raise_for_status()
    people = r.json().get("people", [])[:limit]
    today = date.today().isoformat()
    out = []
    for p in people:
        org = p.get("organization") or {}
        country_name = org.get("country") or "United States"
        country = ISO_COUNTRY.get(country_name, "US")
        tz = DEFAULT_TZ.get(country_name, "America/New_York")
        pid = p.get("id", "")
        out.append({
            "apollo_id": pid,
            "name": p.get("name") or "",
            "company": org.get("name") or "",
            "email": f"pending+{pid}@apollo.invalid",
            "email_verified": "false",
            "role": p.get("title") or "",
            "b2b": "true",
            "employees": str(org.get("estimated_num_employees") or 25),
            "series": org.get("latest_funding_stage") or "A",
            "country": country,
            "timezone": tz,
            "company_snippet": org.get("short_description") or "",
            "signal_snippet": f"Active hiring ({org.get('num_jobs', 1)} open roles) on company careers.",
            "signal_url": org.get("website_url") or "https://apollo.io",
            "signal_verified_on": today,
            "feed_excerpt": "",
            "language": "en",
        })
    return out

def reveal_email(apollo_id):
    key = os.environ["APOLLO_KEY"]
    r = httpx.post(
        "https://api.apollo.io/api/v1/people/bulk_match",
        headers={"X-Api-Key": key, "Content-Type": "application/json"},
        json={"details": [{"id": apollo_id}], "reveal_personal_emails": False},
        timeout=30,
    )
    r.raise_for_status()
    matches = r.json().get("matches") or []
    if not matches:
        return None, False
    person = matches[0] or {}
    email = (person.get("email") or "").strip().lower()
    status = (person.get("email_status") or "").lower()
    verified = status in {"verified", "likely to engage"}
    return email, verified
