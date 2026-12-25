"""Tests for the Salesforce adapter. No network: the sf CLI is faked."""

from datetime import datetime, timedelta, timezone

import pytest

from revenue_engine import audit, matching, salesforce as sf

ROBI, ANA, BEN, GONE = "005ROBI", "005ANA", "005BEN", "005GONE"
# Monday 2026-11-16 15:00 UTC: inside working hours for AMER and EMEA, outside for APAC.
NOW = datetime(2026, 11, 16, 15, 0, tzinfo=timezone.utc)
CREATED = "2026-11-16T14:00:00.000+0000"
FRESH = datetime(2026, 11, 16, 14, 5, tzinfo=timezone.utc)      # five minutes after CREATED

RULES = sf.load_rules("/nonexistent")
RULES["consent"]["regions"] = ["EMEA"]
RULES["working_hours"] = {
    "EMEA": {"tz": "Europe/London", "start": 8, "end": 18},
    "APAC": {"tz": "Asia/Singapore", "start": 8, "end": 18},
}


def acct(id, name, website=None, owner=ROBI, **over):
    base = {"Id": id, "Name": name, "Website": website, "OwnerId": owner,
            "ParentId": None, "Type": None, "LastActivityDate": None,
            "CreatedDate": "2026-01-01T00:00:00.000+0000"}
    base.update(over)
    return base


def lead(**over):
    base = {"Id": "00QLEAD", "Name": "Lena Vogel", "Company": "Hive Metric Co",
            "Email": "lena.vogel@hivemetric.com", "Website": None, "Country": "Germany",
            "State": None, "StateCode": None, "Status": "Open - Not Contacted",
            "CreatedDate": CREATED, "OwnerId": ROBI, "Matched_Account__c": None,
            "Routing_Rule__c": None, "Routing_Note__c": None, "Routing_SLA_Due__c": None,
            "Consent_Given__c": True}
    base.update(over)
    return base


def queues():
    names = ["Relay_AMER_East", "Relay_AMER_West", "Relay_EMEA", "Relay_APAC",
             "Relay_Consent_Hold"]
    return {n: {"Id": f"00G{n}", "Name": n.replace("_", " "), "DeveloperName": n} for n in names}


def org(leads=(), accounts=None, **over):
    accounts = accounts if accounts is not None else [
        acct("001HIVE", "Hivemetric", "hivemetric.com"),
        acct("001PINE", "Pinemetric", "https://www.pinemetric.io/about"),
    ]
    base = dict(leads=list(leads), accounts=accounts,
                users={ROBI: "Robi Powers", ANA: "Ana Ruiz", BEN: "Ben Cole"}, queues=queues())
    base.update(over)
    return sf.Org(**base)


def one(l, o=None, rules=RULES, now=NOW, **kw):
    o = o or org()
    o.leads = [l]
    return sf.route_leads(o, rules, now, **kw)[0]


# --- helpers ---------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("hivemetric.com", "hivemetric.com"),
    ("https://www.Pinemetric.io/about?x=1", "pinemetric.io"),
    ("lena@hivemetric.com", "hivemetric.com"),
    ("", None),
    (None, None),
    ("https://[oops", None),                          # mistyped website, not a crash
])
def test_domain_of(raw, expected):
    assert sf.domain_of(raw) == expected


def test_free_mail_domain_is_ignored_and_website_used():
    assert sf.lead_domain(lead(Email="l@gmail.com", Website="www.hivemetric.com")) == "hivemetric.com"
    assert sf.lead_domain(lead(Email="l@gmail.com")) is None


def test_match_records_agrees_with_policy_bands():
    records = [{"id": "a", "name": "Hivemetric", "domain": "hivemetric.com"},
               {"id": "b", "name": "Pinemetric", "domain": "pinemetric.io"}]
    assert matching.match_records(records, name="x", domain="HIVEMETRIC.com").method == "domain_exact"
    assert matching.match_records(records, name="Hine Metric Co").status == "ambiguous"
    assert matching.match_records([], name="Anything").status == "no_match"


def test_a_missing_rules_file_still_holds_emea_leads():
    assert sf.load_rules("/nonexistent")["consent"]["regions"] == ["EMEA"]


def test_rules_file_overrides_defaults(tmp_path):
    path = tmp_path / "routing.json"
    path.write_text('{"_readme": "x", "round_robin": {"cap_open_leads": 3}}')
    rules = sf.load_rules(path)
    assert rules["round_robin"]["cap_open_leads"] == 3
    assert rules["sla_minutes"]["hot"] == 15          # untouched default
    assert "_readme" not in rules


def test_shipped_rules_file_loads():
    rules = sf.load_rules()
    assert rules["consent"]["regions"] == ["EMEA"]
    assert set(rules["tiebreakers"]) <= {"open_opportunity", "customer", "latest_activity",
                                         "oldest_account"}


# --- matching --------------------------------------------------------------

def test_domain_match_routes_to_account_owner():
    p = one(lead())
    assert (p.match_status, p.match_method, p.match_score) == ("matched", "domain_exact", 100.0)
    assert p.account_id == "001HIVE" and p.rule_fired == "account_owner"
    assert p.new_owner_id == ROBI and "OwnerId" not in p.changes
    assert p.changes["Matched_Account__c"] == "001HIVE"


def test_existing_contact_email_beats_everything():
    o = org(contacts_by_email={"lena@gmail.com": "001PINE"})
    p = one(lead(Email="Lena@Gmail.com", Company="Totally Different"), o)
    assert p.match_method == "contact_email" and p.account_id == "001PINE"


def test_two_different_companies_tied_are_never_guessed():
    p = one(lead(Company="Hine Metric Co", Email="k@gmail.com", Country="Japan"))
    assert p.match_status == "ambiguous" and p.account_id is None
    assert p.rule_fired == "ambiguous_match_to_queue" and p.new_owner_id == "00GRelay_APAC"
    assert "Hivemetric" in p.note and "Pinemetric" in p.note


def test_doubtful_match_waits_for_a_person_even_when_reps_are_free():
    o = org(queue_members={"00GRelay_AMER_East": [ANA, BEN]})
    p = one(lead(Company="Hine Metric Co", Email="k@gmail.com", Country="United States",
                 StateCode="NY"), o)
    assert p.match_status == "ambiguous" and p.match_score == 85.7
    assert p.rule_fired == "ambiguous_match_to_queue"
    assert p.new_owner_id == "00GRelay_AMER_East" and "a person decides" in p.note


@pytest.mark.parametrize("typed,account", [
    ("Summit", "Summit Orthopedics"),
    ("Delta", "Delta Dental"),
    ("Pacific Capital", "Capital"),
    ("Morgan Stanley UK", "Morgan Stanley"),
    ("Northwestern Mutual", "Northwestern Mutual US"),
    ("Cedar Capital Partners II", "Cedar Capital Partners"),
])
def test_part_of_a_name_is_never_a_sure_match(typed, account):
    p = one(lead(Company=typed, Email="x@gmail.com"), org(accounts=[acct("001A", account)]))
    assert p.match_status == "ambiguous" and p.match_score == 89
    assert p.account_id is None and account in p.note


def test_the_whole_name_beats_an_account_that_is_only_part_of_it():
    accounts = [acct("001A", "Delta"), acct("001B", "Delta Dental")]
    p = one(lead(Company="Delta Dental", Email="x@gmail.com"), org(accounts=accounts))
    assert p.match_status == "matched" and p.account_id == "001B"


@pytest.mark.parametrize("typed,accounts", [
    ("Meterhouse GmbH", ["Meterhouse Inc", "Meterhouse GmbH"]),
    ("Delta AB", ["Delta SA"]),
    ("Meterhouse GmbH & Co. KG", ["Meterhouse GmbH", "Meterhouse GmbH & Co. KG"]),
    ("Meterhouse KG", ["Meterhouse GmbH & Co. KG"]),
    ("Nova", ["Nova", "Nova AG", "Nova Inc"]),
    ("Smith & Co", ["Smith LLC"]), ("Smith & Co", ["Smith LLC", "Smith & Co"]),
])
def test_two_legal_forms_are_two_companies(typed, accounts):
    o = org(accounts=[acct(f"001{i}", name) for i, name in enumerate(accounts)])
    p = one(lead(Company=typed, Email="x@gmail.com"), o)
    assert p.match_status == "ambiguous" and p.account_id is None


@pytest.mark.parametrize("typed", ["Meterhouse GmbH", "Meterhouse", "Meterhouse Energy Inc"])
def test_two_legal_forms_on_one_website_wait_for_a_person(typed):
    accounts = [acct("001INC", "Meterhouse Inc", "meterhouse.com", owner=ANA),
                acct("001GMB", "Meterhouse GmbH", "meterhouse.com", owner=BEN)]
    p = one(lead(Company=typed, Email="a@meterhouse.com"), org(accounts=accounts))
    assert p.match_status == "ambiguous" and p.account_id is None
    assert "Meterhouse Inc" in p.note and "Meterhouse GmbH" in p.note


@pytest.mark.parametrize("typed,account", [
    ("Meterhouse GmbH", "Meterhouse"), ("Meterhouse Inc", "Meterhouse Incorporated"),
    ("Meterhouse Pty Ltd", "Meterhouse Ltd"), ("Meterhouse Co., Ltd.", "Meterhouse Ltd"),
    ("Meterhouse & Co", "Meterhouse"), ("Meterhouse B.V.", "Meterhouse BV"),
    ("Meterhouse LLP", "Meterhouse"), ("Meterhouse Oy", "Meterhouse"), ("Meterhouse ApS", "Meterhouse"),
    ("H. P. Inc", "H.P. Inc"), ("SAS", "SAS"), ("A.B.", "AB")])
def test_one_legal_form_is_still_a_sure_match(typed, account):
    p = one(lead(Company=typed, Email="x@gmail.com"), org(accounts=[acct("001A", account)]))
    assert p.match_status == "matched" and p.account_id == "001A"


@pytest.mark.parametrize("site", ["https://www.facebook.com/%s", "https://m.facebook.com/%s",
                                  "uk.linkedin.com/company/%s", "yelp.com/biz/%s", "fb.com/%s",
                                  "tiktok.com/@%s", "gmail.com"])
def test_a_shared_site_is_not_a_company_domain(site):
    page = lambda name: site % name if "%s" in site else site
    accounts = [acct("001ZED", "Zed Plumbing", page("zed"), owner=ANA),
                acct("001BOB", "Bobs Bakery", page("bobsbakery"), owner=BEN)]
    p = one(lead(Company="Bobs Bakery", Email="bob@gmail.com", Website=page("bobsbakery")),
            org(accounts=accounts))
    assert (p.account_id, p.match_method, p.new_owner_id) == ("001BOB", "fuzzy_name", BEN)


@pytest.mark.parametrize("typed", ["Hive Metric", "HIVEMETRIC GmbH", "Hivemetric AG"])
def test_a_space_or_a_company_form_does_not_lose_the_match(typed):
    p = one(lead(Company=typed, Email="x@gmail.com"))
    assert p.match_status == "matched" and p.account_id == "001HIVE"


def test_a_split_name_matches_whatever_the_word_order():
    accounts = [acct("001M", "Meterhouse"), acct("001P", "Pinemetric")]
    for typed, account_id in (("Meter House", "001M"), ("Pine Metric", "001P")):
        p = one(lead(Company=typed, Email="x@gmail.com"), org(accounts=accounts))
        assert p.match_status == "matched" and p.account_id == account_id


def test_duplicate_accounts_on_one_domain_use_open_opportunity_tiebreak():
    accounts = [acct("001A", "Hivemetric", "hivemetric.com", owner=ANA),
                acct("001B", "Hivemetric Inc", "www.hivemetric.com", owner=BEN)]
    p = one(lead(), org(accounts=accounts, open_opps={"001B": 2}))
    assert p.account_id == "001B" and p.new_owner_id == BEN
    assert p.duplicate_accounts == ["001A", "001B"]
    assert "2 duplicate accounts, tiebreak open_opportunity" in p.note


def test_duplicate_tiebreak_falls_through_to_customer_then_activity_then_age():
    a = acct("001A", "Hivemetric", "hivemetric.com")
    b = acct("001B", "Hivemetric", "hivemetric.com", Type="Customer - Direct")
    idx = sf.AccountIndex(org(accounts=[a, b]), RULES)
    assert sf.tiebreak([a, b], idx, RULES) == (b, "customer")
    c = acct("001C", "Hivemetric", "hivemetric.com", LastActivityDate="2026-11-01")
    assert sf.tiebreak([a, c], idx, RULES) == (c, "latest_activity")
    d = acct("001D", "Hivemetric", "hivemetric.com", CreatedDate="2020-01-01T00:00:00.000+0000")
    assert sf.tiebreak([a, d], idx, RULES) == (d, "oldest_account")
    assert sf.tiebreak([a, dict(a, Id="001Z")], idx, RULES)[1] == "lowest_id"


def test_same_name_duplicates_without_domain_are_tiebroken_not_ambiguous():
    accounts = [acct("001A", "Northwind Traders"), acct("001B", "Northwind Traders, Inc.")]
    p = one(lead(Company="Northwind Traders", Email="x@gmail.com"),
            org(accounts=accounts, open_opps={"001A": 1}))
    assert p.match_status == "matched" and p.account_id == "001A"
    assert len(p.duplicate_accounts) == 2


def test_no_match_goes_to_territory_queue():
    p = one(lead(Company="Zzyzx Aerospace", Email="a@zzyzx.aero"))
    assert p.match_status == "no_match" and p.rule_fired == "territory_queue"
    assert p.new_owner_id == "00GRelay_EMEA" and "Matched_Account__c" not in p.changes


def test_us_state_picks_east_or_west_queue():
    kw = dict(Company="Zzyzx", Email=None, Country="United States")
    assert one(lead(StateCode="NY", **kw)).new_owner_id == "00GRelay_AMER_East"
    assert one(lead(StateCode="CA", **kw)).new_owner_id == "00GRelay_AMER_West"


def test_unknown_country_uses_fallback_territory_and_says_so():
    p = one(lead(Company="Zzyzx", Email=None, Country="Atlantis"))
    assert p.rule_fired == "fallback_territory_queue" and p.fallback_used


def test_unknown_country_is_flagged_when_a_rep_gets_the_lead():
    o = org(queue_members={"00GRelay_AMER_West": [ANA]})
    p = one(lead(Company="Zzyzx", Email=None, Country="Atlantis"), o)
    assert p.new_owner_id == ANA and p.fallback_used


@pytest.mark.parametrize("country", ["USA", "US", "United States of America"])
def test_other_names_for_the_united_states_are_known(country):
    p = one(lead(Company="Zzyzx", Email=None, Country=country, StateCode="NY",
                 Consent_Given__c=False))
    assert p.territory == "AMER-East" and not p.fallback_used
    assert p.rule_fired == "territory_queue"


# --- owner resolution ------------------------------------------------------

def test_inactive_owner_climbs_to_parent_account_owner():
    accounts = [acct("001PARENT", "Globex Holdings", "globex.com", owner=ANA),
                acct("001CHILD", "Globex Germany", "globex.de", owner=GONE, ParentId="001PARENT")]
    p = one(lead(Company="Globex Germany", Email="h@globex.de"), org(accounts=accounts))
    assert p.account_id == "001CHILD"                 # matched record stays the subsidiary
    assert p.rule_fired == "parent_account_owner" and p.new_owner_id == ANA


def test_ultimate_parent_mode_routes_to_top_of_hierarchy():
    rules = sf.load_rules("/nonexistent")
    rules["hierarchy"]["mode"] = "ultimate_parent"
    accounts = [acct("001TOP", "Globex Holdings", "globex.com", owner=ANA),
                acct("001MID", "Globex Europe", "globex.eu", owner=BEN, ParentId="001TOP"),
                acct("001LOW", "Globex Germany", "globex.de", owner=ROBI, ParentId="001MID")]
    p = one(lead(Email="h@globex.de"), org(accounts=accounts), rules=rules)
    assert p.rule_fired == "ultimate_parent_owner" and p.new_owner_id == ANA


def test_parent_cycle_does_not_loop_forever():
    accounts = [acct("001A", "Loop A", "loop.com", owner=GONE, ParentId="001B"),
                acct("001B", "Loop B", "loopb.com", owner=GONE, ParentId="001A")]
    p = one(lead(Email="x@loop.com"), org(accounts=accounts))
    assert p.rule_fired == "account_owner_inactive_to_queue" and p.fallback_used


def test_customer_account_is_labelled_and_gets_hot_sla():
    accounts = [acct("001HIVE", "Hivemetric", "hivemetric.com", Type="Customer - Direct")]
    p = one(lead(), org(accounts=accounts), now=FRESH)
    assert p.rule_fired == "customer_account_owner"
    assert p.sla_due == "2026-11-16T14:15:00.000Z"    # created 14:00 + 15 min


# --- consent, duplicate leads ----------------------------------------------

def test_emea_lead_without_consent_is_held():
    p = one(lead(Consent_Given__c=False))
    assert p.rule_fired == "consent_hold" and p.new_owner_id == "00GRelay_Consent_Hold"
    assert p.account_id == "001HIVE"                  # still matched, just not workable
    assert "no consent on record for EMEA" in p.note


@pytest.mark.parametrize("country", ["Italy", "Poland", "Norway", "Switzerland", "Atlantis",
                                     "", None])
def test_no_consent_means_hold_in_all_of_europe_and_in_an_unknown_country(country):
    p = one(lead(Consent_Given__c=False, Country=country))
    assert p.rule_fired == "consent_hold" and p.new_owner_id == "00GRelay_Consent_Hold"


def test_consent_rule_only_applies_to_configured_regions():
    p = one(lead(Consent_Given__c=False, Country="United States", StateCode="NY"))
    assert p.rule_fired == "account_owner"


def test_duplicate_lead_follows_the_first_leads_owner():
    o = org(queue_members={"00GRelay_EMEA": [ANA, BEN]})
    first = lead(Id="00Q1", Company="Zzyzx", Email="sam@zzyzx.aero", CreatedDate=CREATED)
    again = lead(Id="00Q2", Company="Zzyzx GmbH", Email="SAM@zzyzx.aero",
                 CreatedDate="2026-11-16T14:30:00.000+0000")
    o.leads = [again, first]                          # order in must not matter
    by_id = {p.lead_id: p for p in sf.route_leads(o, RULES, NOW)}
    assert by_id["00Q1"].rule_fired == "round_robin_least_loaded"
    assert by_id["00Q2"].rule_fired == "duplicate_lead_same_owner"
    assert by_id["00Q2"].new_owner_id == by_id["00Q1"].new_owner_id


def test_leads_without_an_email_are_not_the_same_person():
    old = lead(Id="00Q1", Email=None, Company="Zzyzx", OwnerId=ANA,
               Routing_Rule__c="round_robin_least_loaded")
    new = lead(Id="00Q2", Email=None, Website="hivemetric.com")
    p = sf.route_leads(org([old, new]), RULES, NOW)[1]
    assert p.rule_fired == "account_owner" and p.new_owner_id == ROBI


def test_older_waiting_lead_follows_the_rep_who_has_the_newer_one():
    older = lead(Id="00Q1", Company="Zzyzx", Email="sam@zzyzx.aero", OwnerId="00GRelay_EMEA",
                 Routing_Rule__c="territory_queue", CreatedDate="2026-11-16T09:00:00.000+0000")
    newer = lead(Id="00Q2", Company="Zzyzx", Email="sam@zzyzx.aero", OwnerId=BEN,
                 Routing_Rule__c="round_robin_least_loaded")
    o = org([older, newer], queue_members={"00GRelay_EMEA": [ANA, BEN]}, lead_load={BEN: 5})
    p = sf.route_leads(o, RULES, NOW)[0]
    assert p.rule_fired == "duplicate_lead_same_owner" and p.new_owner_id == BEN
    newer["OwnerId"] = GONE                           # but never a rep who has left
    assert sf.route_leads(o, RULES, NOW)[0].new_owner_id == ANA


# --- round robin -----------------------------------------------------------

def unmatched(i, **over):
    return lead(Id=f"00Q{i}", Name=f"Lead {i}", Company=f"Unknown {i}", Email=f"p{i}@u{i}.example",
                **over)


def test_round_robin_spreads_a_batch_by_load():
    o = org([unmatched(i) for i in range(4)], queue_members={"00GRelay_EMEA": [ANA, BEN]},
            lead_load={ANA: 2})
    owners = [p.new_owner_id for p in sf.route_leads(o, RULES, NOW)]
    assert owners == [BEN, BEN, ANA, BEN]             # Ben catches up to Ana first
    assert all(p.rule_fired == "round_robin_least_loaded" for p in sf.route_leads(o, RULES, NOW))


def test_round_robin_skips_inactive_members_and_respects_cap():
    rules = sf.load_rules("/nonexistent")
    rules["round_robin"]["cap_open_leads"] = 1
    o = org([unmatched(i) for i in range(3)], queue_members={"00GRelay_EMEA": [GONE, ANA]})
    props = sf.route_leads(o, rules, NOW)
    assert props[0].new_owner_id == ANA
    assert props[1].new_owner_id == "00GRelay_EMEA" and "all reps at cap" in props[1].note


def test_outside_working_hours_lead_waits_in_queue():
    o = org(queue_members={"00GRelay_APAC": [ANA]})
    p = one(unmatched(1, Country="Japan"), o)         # 15:00 UTC is 23:00 in Singapore
    assert p.new_owner_id == "00GRelay_APAC" and "outside working hours" in p.note


def test_queue_without_members_keeps_the_lead():
    p = one(unmatched(1))
    assert p.new_owner_id == "00GRelay_EMEA" and "no active members" in p.note


def test_missing_queue_changes_no_owner():
    p = one(unmatched(1), org(queues={}))
    assert p.rule_fired == "no_queue_configured" and p.fallback_used
    assert p.new_owner_id is None and "OwnerId" not in p.changes


# --- idempotency -----------------------------------------------------------

def test_lead_a_rep_already_owns_is_not_reshuffled():
    settled = lead(OwnerId=ANA, Routing_Rule__c="round_robin_least_loaded")
    p = one(settled, org(queue_members={"00GRelay_EMEA": [ANA, BEN]}))
    assert p.rule_fired == "already_routed" and p.changes == {}
    assert one(settled, reroute=True).rule_fired == "account_owner"


def test_first_run_leaves_a_working_reps_lead_alone():
    o = org(queue_members={"00GRelay_EMEA": [ANA, BEN]}, lead_load={BEN: 9})
    p = one(lead(OwnerId=BEN, Status="Working - Contacted"), o)
    assert p.rule_fired == "already_routed" and p.changes == {}
    # Robi takes leads in and works no queue, so his new lead is still routed.
    assert one(unmatched(1, OwnerId=ROBI), o).new_owner_id == ANA


def test_a_reps_own_lead_still_needs_consent_the_first_time():
    o = org(queue_members={"00GRelay_EMEA": [BEN]})
    assert one(lead(OwnerId=BEN, Consent_Given__c=False), o).rule_fired == "consent_hold"


def test_second_pass_proposes_no_changes():
    l = unmatched(1)
    first = one(l)
    routed = dict(l, **first.changes)
    assert one(routed).changes == {}


# --- SLA -------------------------------------------------------------------

def test_sla_due_depends_on_how_hot_the_lead_is():
    assert one(unmatched(1), now=FRESH).sla_due == "2026-11-16T18:00:00.000Z"       # default 240
    assert one(lead(), now=FRESH).sla_due == "2026-11-16T15:00:00.000Z"             # matched 60
    hot = org(open_opps={"001HIVE": 1})
    assert one(lead(), hot, now=FRESH).sla_due == "2026-11-16T14:15:00.000Z"


def test_an_old_lead_seen_for_the_first_time_is_not_handed_over_late():
    old = lead(CreatedDate="2026-11-12T10:00:00.000+0000")
    p = one(old)
    assert p.new_owner_id == ROBI and p.sla_due == "2026-11-16T16:00:00.000Z"       # now + 60
    old.update(p.changes)
    assert sf.sla_breaches(org([old]), RULES, NOW + timedelta(minutes=1)) == []


def test_a_lead_that_stays_in_a_queue_stays_late():
    o = org(accounts=[], users={ROBI: "Robi Powers"})
    l = lead(CreatedDate="2026-11-12T10:00:00.000+0000")
    l.update(one(l, o).changes)
    due = l["Routing_SLA_Due__c"]
    assert l["OwnerId"].startswith("00G") and sf.parse_sf_datetime(due) < NOW
    for hours in (1, 24, 48):
        assert one(l, o, now=NOW + timedelta(hours=hours)).changes == {}
    assert l["Routing_SLA_Due__c"] == due


def test_reroute_to_a_different_rep_starts_the_clock_again():
    late = sf.format_sf_datetime(NOW - timedelta(hours=2))
    moved = one(lead(OwnerId=BEN, Routing_Rule__c="account_owner", Routing_SLA_Due__c=late),
                reroute=True)
    assert moved.new_owner_id == ROBI and moved.sla_due == "2026-11-16T16:00:00.000Z"
    stayed = one(lead(OwnerId=ROBI, Routing_Rule__c="account_owner", Routing_SLA_Due__c=late),
                 reroute=True)
    assert "Routing_SLA_Due__c" not in stayed.changes


def test_a_lead_without_consent_goes_to_the_hold_queue_once_it_exists():
    members = {"00GRelay_EMEA": [ANA]}
    l = lead(OwnerId=ANA, Routing_Rule__c="no_queue_configured", Consent_Given__c=False)
    p = one(l, org(queue_members=members))
    assert (p.rule_fired, p.new_owner_id) == ("consent_hold", "00GRelay_Consent_Hold")


def test_a_held_lead_that_a_rep_took_is_still_reported_late():
    late = sf.format_sf_datetime(NOW - timedelta(hours=2))
    l = lead(OwnerId=ANA, Routing_Rule__c="consent_hold", Routing_SLA_Due__c=late)
    assert [b.action for b in sf.sla_breaches(org([l]), RULES, NOW)] == ["with_rep"]


def test_a_lead_nobody_could_take_moves_once_the_queue_exists():
    missing = {k: v for k, v in queues().items() if k != "Relay_EMEA"}
    l = lead(Company="Unknown", Email="x@gmail.com")
    l.update(one(l, org(queues=missing)).changes)
    assert l["Routing_Rule__c"] == "no_queue_configured" and l["OwnerId"] == ROBI
    assert one(l).new_owner_id == "00GRelay_EMEA"


@pytest.mark.parametrize("rule", ["account_owner", "customer_account_owner", "parent_account_owner",
                                  "ultimate_parent_owner", "round_robin_least_loaded",
                                  "duplicate_lead_same_owner"])
def test_every_lead_the_router_gave_out_can_be_taken_back(rule):
    late = sf.format_sf_datetime(NOW - timedelta(hours=2))
    l = lead(OwnerId=ANA, Routing_Rule__c=rule, Routing_SLA_Due__c=late)
    assert [b.action for b in sf.sla_breaches(org([l]), RULES, NOW)] == ["requeue"]


def test_the_deadline_check_leaves_out_a_lead_without_consent():
    late = sf.format_sf_datetime(NOW - timedelta(hours=2))
    held = lead(OwnerId="00GRelay_Consent_Hold", Routing_Rule__c="consent_hold",
                Consent_Given__c=False, Routing_SLA_Due__c=late)
    assert sf.sla_breaches(org([held]), RULES, NOW) == []
    held["Consent_Given__c"] = True             # ticked, and not routed again yet
    assert sf.sla_breaches(org([held]), RULES, NOW) == []
    withdrawn = lead(OwnerId=ANA, Routing_Rule__c="account_owner",
                     Consent_Given__c=False, Routing_SLA_Due__c=late)
    assert sf.sla_breaches(org([withdrawn]), RULES, NOW) == []
    withdrawn["Consent_Given__c"] = True        # back again: the old due time still counts
    assert [b.action for b in sf.sla_breaches(org([withdrawn]), RULES, NOW)] == ["requeue"]
    no_hold = {k: v for k, v in queues().items() if k != "Relay_Consent_Hold"}
    p = one(lead(Consent_Given__c=False), org(queues=no_hold))
    assert p.rule_fired == "no_queue_configured" and p.sla_due is None


def test_a_rep_who_already_holds_the_lead_gets_a_fresh_clock_too():
    l = lead(OwnerId=ROBI, Routing_Rule__c="no_queue_configured",
             Routing_SLA_Due__c=sf.format_sf_datetime(NOW - timedelta(hours=2)))
    p = one(l)
    assert p.new_owner_id == ROBI and p.sla_due == "2026-11-16T16:00:00.000Z"


def test_sla_breach_requeues_a_reps_lead_and_reports_queue_leads():
    late = "2026-11-16T14:00:00.000+0000"
    o = org([
        lead(Id="00Q1", OwnerId=ANA, Routing_SLA_Due__c=late, Routing_Rule__c="account_owner"),
        lead(Id="00Q2", OwnerId="00GRelay_EMEA", Routing_SLA_Due__c=late),
        lead(Id="00Q3", OwnerId=ANA, Routing_SLA_Due__c=late, Status="Working - Contacted"),
        lead(Id="00Q4", OwnerId=ANA, Routing_SLA_Due__c="2026-11-16T16:00:00.000+0000"),
    ])
    breaches = {b.lead_id: b for b in sf.sla_breaches(o, RULES, NOW)}
    assert set(breaches) == {"00Q1", "00Q2"}
    assert breaches["00Q1"].action == "requeue" and breaches["00Q1"].minutes_late == 60
    assert breaches["00Q1"].changes["OwnerId"] == "00GRelay_EMEA"
    assert breaches["00Q2"].action == "in_queue" and breaches["00Q2"].changes == {}


def test_late_lead_waits_for_a_person_instead_of_going_back_to_the_same_rep():
    l = lead(OwnerId="00GRelay_EMEA", Routing_Rule__c="sla_breach_requeued")
    p = one(l)
    assert p.rule_fired == "sla_breach_requeued" and p.changes == {}
    assert one(l, reroute=True).new_owner_id == ROBI


@pytest.mark.parametrize("rule", ["sla_breach_requeued", "ambiguous_match_to_queue",
                                  "territory_queue", "no_queue_configured"])
def test_the_deadline_check_leaves_a_lead_a_person_handed_over(rule):
    l = lead(OwnerId=BEN, Routing_Rule__c=rule,
             Routing_SLA_Due__c=sf.format_sf_datetime(NOW - timedelta(hours=1)))
    breach = sf.sla_breaches(org([l]), RULES, NOW)[0]
    assert (breach.action, breach.changes) == ("with_rep", {})


def test_a_lead_that_waited_past_its_deadline_gets_a_new_one_with_its_rep():
    l = lead(OwnerId="00GRelay_EMEA", Routing_Rule__c="territory_queue",
             Routing_SLA_Due__c=sf.format_sf_datetime(NOW - timedelta(hours=2)))
    p = one(l)
    assert p.new_owner_id == ROBI
    l.update(p.changes)
    assert sf.parse_sf_datetime(l["Routing_SLA_Due__c"]) > NOW
    assert sf.sla_breaches(org([l]), RULES, NOW + timedelta(minutes=1)) == []


def test_the_note_says_when_the_country_is_a_guess():
    assert "territory is a guess" in one(lead(Country="Atlantis")).note
    for country in ("UK", "GB", "Germany"):
        assert "guess" not in one(lead(Country=country)).note


def test_the_clock_starts_when_consent_arrives():
    held = lead(Company="Unknown", Email="x@gmail.com", Routing_Rule__c="consent_hold",
                OwnerId="00GRelay_Consent_Hold")
    assert one(held).sla_due == "2026-11-17T09:00:00.000Z"       # 15:00 + 240 min, day ends 18:00


def test_deadline_starts_when_consent_arrives_and_then_stays():
    held = lead(Consent_Given__c=False, CreatedDate="2026-11-13T10:00:00.000+0000")
    held.update(one(held).changes)
    assert held["Routing_SLA_Due__c"] is None         # nobody may work it, so no clock runs
    held["Consent_Given__c"] = True
    p = one(held)
    assert p.sla_due == "2026-11-16T16:00:00.000Z"    # now + 60 minutes, not Friday
    held.update(p.changes, OwnerId="00GRelay_EMEA")
    assert one(held, now=NOW + timedelta(minutes=5)).sla_due == p.sla_due


@pytest.mark.parametrize("start,due", [
    ("2026-11-16T14:00", "2026-11-16T15:00"),         # Monday afternoon: one hour later
    ("2026-11-16T17:30", "2026-11-17T08:30"),         # 30 minutes today, 30 tomorrow
    ("2026-11-16T23:00", "2026-11-17T09:00"),         # at night: from opening time
    ("2026-11-20T17:30", "2026-11-23T08:30"),         # over the weekend
])
def test_the_deadline_clock_only_runs_in_working_hours(start, due):
    at = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)   # London is on UTC here
    assert sf.due_time("EMEA", RULES, at, 60) == datetime.fromisoformat(due).replace(
        tzinfo=timezone.utc)


def test_lead_from_last_night_is_not_late_when_a_rep_gets_it():
    morning = datetime(2026, 11, 17, 8, 5, tzinfo=timezone.utc)
    l = unmatched(1, CreatedDate="2026-11-16T23:00:00.000+0000")
    l.update(one(l, org(queue_members={"00GRelay_EMEA": [ANA]}), now=morning).changes)
    assert l["OwnerId"] == ANA
    assert sf.sla_breaches(org([l]), RULES, morning + timedelta(minutes=1)) == []


def test_a_work_email_at_a_shared_site_matches_by_name():
    accounts = [acct("001ACME", "Acme", "linkedin.com/company/acme", owner=ANA),
                acct("001LI", "LinkedIn Corporation", "https://www.linkedin.com/", owner=BEN),
                acct("001NF", "Netflix", "netflix.com", owner=BEN)]
    p = one(lead(Company="LinkedIn", Email="jane@linkedin.com"), org(accounts=accounts))
    assert (p.account_id, p.match_method) == ("001LI", "fuzzy_name")
    p = one(lead(Company="N", Email="a@netflix.com"), org(accounts=accounts))
    assert (p.account_id, p.match_method) == ("001NF", "domain_exact")


# --- org I/O ---------------------------------------------------------------

class FakeClient:
    org = "fake-org"

    def __init__(self, leads, fail_on=()):
        self.leads, self.updates, self.fail_on = leads, [], fail_on

    def query(self, soql):
        if "COUNT(Id)" in soql:
            return []
        if "FROM Lead" in soql:
            return self.leads
        if "FROM Account" in soql:
            return [acct("001HIVE", "Hivemetric", "hivemetric.com")]
        if "FROM User" in soql:
            return [{"Id": ROBI, "Name": "Robi Powers"}]
        if "FROM GroupMember" in soql or "FROM Contact" in soql:
            return []
        if "FROM Group" in soql:
            return list(queues().values())
        raise AssertionError(soql)

    def update(self, sobject, record_id, values):
        if record_id in self.fail_on:
            raise sf.SalesforceError("validation rule")
        self.updates.append((sobject, record_id, values))


def test_dry_run_writes_nothing_but_audits(tmp_path):
    client = FakeClient([lead()])
    sf.route_org(client, apply=False, runs_dir=tmp_path, now=NOW, rules=RULES)
    assert client.updates == []
    assert [r["stage"] for r in audit.read_tail(10, runs_dir=tmp_path)] == ["sf_match", "sf_route"]


def test_apply_writes_changes_then_is_idempotent(tmp_path):
    l = lead()
    client = FakeClient([l])
    sf.route_org(client, apply=True, runs_dir=tmp_path, now=NOW, rules=RULES)
    (sobject, record_id, values), = client.updates
    assert (sobject, record_id) == ("Lead", "00QLEAD")
    assert values["Routing_Rule__c"] == "account_owner" and values["Matched_Account__c"] == "001HIVE"
    assert audit.read_tail(1, runs_dir=tmp_path)[0]["rule_fired"] == "lead_updated"
    client.leads = [dict(l, **values)]
    client.updates = []
    sf.route_org(client, apply=True, runs_dir=tmp_path, now=NOW, rules=RULES)
    assert client.updates == []
    assert audit.read_tail(1, runs_dir=tmp_path)[0]["rule_fired"] == "no_change"


def test_check_sla_applies_requeue_and_audits(tmp_path):
    client = FakeClient([lead(OwnerId=ROBI, Routing_Rule__c="round_robin_least_loaded",
                               Routing_SLA_Due__c="2026-11-16T14:00:00.000+0000")])
    breaches = sf.check_sla(client, apply=True, runs_dir=tmp_path, now=NOW, rules=RULES)
    assert len(breaches) == 1 and client.updates[0][2]["Routing_Rule__c"] == "sla_breach_requeued"
    assert audit.read_tail(1, runs_dir=tmp_path)[0]["stage"] == "sf_sla"


def test_client_builds_update_command_with_quoted_values():
    calls = []
    client = sf.SalesforceClient("my-org", runner=lambda args: calls.append(args) or {})
    client.update("Lead", "00Q1", {"OwnerId": "00G1", "Routing_Note__c": "o'brien; x",
                                   "Consent_Given__c": True})
    args = calls[0]
    assert args[:3] == ["data", "update", "record"]
    assert args[args.index("--values") + 1] == (
        'OwnerId="00G1" Routing_Note__c="o\'brien; x" Consent_Given__c=true')
    client.update("Lead", "00Q1", {"Routing_Note__c": 'the "old" Macy\'s'})
    assert calls[1][-1] == "Routing_Note__c=\"the 'old' Macy's\""


def test_route_org_rejects_a_bad_lead_id():
    with pytest.raises(sf.SalesforceError):
        sf.route_org(FakeClient([]), lead_id="x' OR Name != '")


def test_single_lead_run_still_sees_the_other_leads(tmp_path):
    first = lead(Id="00Q000000000001AAA", Company="Zzyzx", Email="sam@zzyzx.aero", OwnerId=ROBI,
                 Routing_Rule__c="round_robin_least_loaded")
    again = lead(Id="00Q000000000002AAA", Company="Zzyzx", Email="sam@zzyzx.aero", OwnerId=ANA)
    client = FakeClient([first, again])
    for lead_id in ("00Q000000000002AAA", "00Q000000000002"):         # 18 or 15 characters
        p, = sf.route_org(client, lead_id=lead_id, runs_dir=tmp_path, now=NOW, rules=RULES)
        assert p.rule_fired == "duplicate_lead_same_owner" and p.new_owner_id == ROBI


def test_one_failed_write_is_logged_and_does_not_stop_the_rest(tmp_path, capsys):
    client = FakeClient([lead(Id="00Q1"), lead(Id="00Q2")], fail_on={"00Q1"})
    proposals = sf.route_org(client, apply=True, runs_dir=tmp_path, now=NOW, rules=RULES)
    assert [u[1] for u in client.updates] == ["00Q2"]
    writes = [r for r in audit.read_tail(10, runs_dir=tmp_path) if r["stage"] == "sf_write"]
    assert [r["rule_fired"] for r in writes] == ["write_failed", "lead_updated"]
    assert writes[0]["decision"]["written"] is False
    sf._print(proposals, applied=True)
    assert "failed  validation rule" in capsys.readouterr().out


def test_missing_cli_raises_clear_error(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError
    monkeypatch.setattr(sf.subprocess, "run", boom)
    with pytest.raises(sf.SalesforceError, match="not installed"):
        sf._run_sf(["data", "query"])


def test_bench_routes_a_generated_batch_without_an_org():
    result = sf.bench(300, n_accounts=200)
    assert result["leads"] == 300 and result["matched"] > 100
