"""quotapilot plan_credits and pace_profile: when to spend an on-demand reset, by simulation."""

import random
from datetime import datetime, timedelta, timezone

import pytest

from quotapilot import Account, Config, Credit, pace_profile, plan_credits
from quotapilot.plan import _pick, _Track, _window

UTC = timezone.utc
NOW = datetime(2026, 11, 19, 0, 0, tzinfo=UTC)
CFG = Config()


def h(n):
    return NOW + timedelta(hours=n)


def off(row):
    return (datetime.fromisoformat(row["planned_at"]) - NOW).total_seconds() / 3600


def plan(accounts, credits, pace, **kw):
    return plan_credits(accounts, credits, pace, NOW, **kw)


def first(out):
    return out["credits"][0]


def full(exp, **kw):
    return Credit("A", "c", "full", h(exp), **kw)


def test_a_ceiling_far_reset_spends_now():
    r = first(plan([Account("A", 100, h(96))], [full(300)], 1.5))
    assert r["decision"] == "now" and r["reason"] == "pool_dry"
    assert r["value_pct"] == pytest.approx(99, abs=0.5)
    assert off(r) <= 0.25


def test_b_natural_reset_soon_plans_next_week():
    r = first(plan([Account("A", 100, h(3))], [full(300)], 1.5))
    assert r["now_value_pct"] == pytest.approx(4.5, abs=0.5)
    assert r["decision"] == "planned"
    assert off(r) > 3 and r["value_pct"] > 4.5
    print("b", r["decision"], off(r), r["value_pct"])


def test_c_waits_until_b_is_drained():
    accounts = [Account("A", 100, h(100)), Account("B", 39, h(150))]
    r = first(plan(accounts, [full(300)], 2))
    assert r["decision"] == "planned" and r["reason"] == "pool_dry"
    assert off(r) == pytest.approx(30, abs=0.5)
    assert r["now_value_pct"] == pytest.approx(r["value_pct"], abs=0.5)
    print("c", r["decision"], off(r), r["value_pct"])


def test_d_expiring_with_the_pool_running_dry():
    accounts = [Account("A", 80, h(120)), Account("B", 100, h(300))]
    r = first(plan(accounts, [full(20)], 2))
    assert r["decision"] in ("planned", "now") and r["value_pct"] >= 1
    assert off(r) < 19.01


def test_e_nothing_to_recover():
    accounts = [Account("A", 10, h(300)), Account("B", 100, h(300))]
    accounts[1] = Account("B", 0, h(300))
    r = first(plan(accounts, [full(20)], 1))
    assert (r["decision"], r["reason"]) == ("let_expire", "nothing_to_recover")
    assert r["planned_at"] is None and r["value_pct"] == 0


def test_f_secondary():
    acc = [Account("A", 10, h(100), 100, h(100))]
    sc = Credit("A", "s", "secondary", h(200))
    r = first(plan(acc, [sc], 1, secondary_pace=0))
    assert r["reason"] == "no_secondary_work" and r["decision"] in ("let_expire", "keep")
    r = first(plan(acc, [sc], 1, secondary_pace=None))
    assert (r["decision"], r["reason"]) == ("fallback", "no_secondary_history")
    r = first(plan(acc, [sc], 1, secondary_pace=1.0))
    assert r["decision"] == "now" and r["value_pct"] > 50


def test_f2_secondary_blocked_by_weekly_ceiling():
    acc = [Account("A", 100, h(100), 100, h(100))]
    sc = Credit("A", "s", "secondary", h(400))
    r = first(plan(acc, [sc], 1, secondary_pace=1.0))
    # weekly is at its ceiling for 100 h: the secondary reset is worth nothing until it refills
    assert r["decision"] != "now" or r["value_pct"] < 1


def test_g_keep_date_versus_restart_window():
    acc = [Account("A", 100, h(3))]
    r = first(plan(acc, [full(30)], 3))
    assert r["decision"] == "planned" and r["now_value_pct"] == pytest.approx(9, abs=0.5)
    print("g keep", r["decision"], off(r), r["value_pct"])
    cfg = Config(credit_semantics="restart_window")
    acc = [Account("A", 100, h(100))]
    r = first(plan(acc, [full(30)], 3, config=cfg))
    assert r["decision"] == "now" and r["value_pct"] > 50
    # the same account under keep_date: its own reset is 100 h away, the credit expires in 30 h
    k = first(plan(acc, [full(30)], 3))
    assert k["decision"] == "now" and k["value_pct"] == pytest.approx(99, abs=0.5)
    print("g restart", r["decision"], off(r), r["value_pct"])


def test_h_second_credit_sees_the_first_spend():
    accounts = [Account("A", 100, h(100)), Account("B", 100, h(100))]
    credits = [Credit("A", "a", "full", h(300)), Credit("B", "b", "full", h(310))]
    out = plan(accounts, credits, 1)["credits"]
    assert out[0]["decision"] == "now"
    # once A is spent, B's spend is worth 1 point: under the minimum of 10 (0.4.0 planned it)
    assert (out[1]["decision"], out[1]["reason"]) == ("keep", "low_share")
    assert out[1]["value_pct"] < 10


def test_i_forecast_covered_hours():
    out = plan([Account("A", 100, h(100))], [full(300)], 1.5)
    f = out["forecast"]
    assert f["baseline_mode"] == "short" and f["covered_hours"] > 0
    assert f["covered_by"] == ["c"]
    assert f["dry_hours"] < f["baseline_dry_hours"]


def _history(days, hour_of_day=16):
    out = []
    used = 0.0
    start = NOW - timedelta(days=days)
    for d in range(days):
        for hh in range(24):
            at = start + timedelta(days=d, hours=hh)
            out.append((at, "A", used))
            if hh == hour_of_day:
                used += 5
    return out


def test_j_pace_profile():
    assert pace_profile(_history(2), NOW) is None
    p = pace_profile(_history(4), NOW)
    assert p is not None and len(p) == 24
    assert max(range(24), key=lambda i: p[i]) == 16
    assert sum(p) / 24 == pytest.approx(1.0, abs=1e-9)
    assert all(v > 0 for v in p)
    flat = [(NOW - timedelta(days=4, hours=-i), "A", 1.0) for i in range(97)]
    assert pace_profile(flat, NOW) is None


def test_j2_profile_shapes_the_plan():
    prof = [0.05] * 24
    prof[16] = 24 - 0.05 * 23
    out = plan_credits([Account("A", 100, h(96))], [full(300)], 1.5, NOW, profile=prof)
    assert first(out)["decision"] in ("now", "planned")


def test_k_determinism():
    accounts = [Account("A", 100, h(100)), Account("B", 30, h(150))]
    credits = [full(300), Credit("B", "b", "full", h(200))]
    assert plan(accounts, credits, 2) == plan(accounts, credits, 2)


def test_naive_datetimes_raise():
    with pytest.raises(ValueError):
        plan_credits([], [], 1, datetime(2026, 11, 19))
    with pytest.raises(ValueError):
        plan_credits([Account("A", 1, datetime(2026, 11, 20))], [], 1, NOW)
    with pytest.raises(ValueError):
        pace_profile([], datetime(2026, 11, 19))


def test_unknown_not_usable_and_dead_credits():
    accounts = [Account("A", 100, h(100)), Account("U", None, None)]
    credits = [
        Credit("U", "u", "full", h(50)),
        Credit("A", "nu", "full", h(60), usable=False),
        Credit("A", "gone", "full", h(70), left=0),
        Credit("A", "old", "full", h(-1)),
    ]
    out = plan(accounts, credits, 1)["credits"]
    assert [(r["id"], r["decision"], r["reason"]) for r in out] == [
        ("u", "unknown", "account_unread"),
        ("nu", "keep", "not_usable"),
    ]


def test_long_expiry_no_gain_is_keep():
    # the pool loses 90 points at its reset in the week: surplus, kept (0.4.0 said no_gain_at_pace)
    r = first(plan([Account("A", 0, h(100))], [full(2000)], 0.1))
    assert (r["decision"], r["reason"]) == ("keep", "pool_surplus")


def _eligible_best(track, c, planned, end, times, cfg):
    """Best value over grid moments that the rules let through: the minimum, and the share of
    what the spend clears unless the credit is inside the expiry margin."""
    soon = (c.expires - NOW).total_seconds() / 3600 <= cfg.credit_expiry_margin_h
    best = 0.0
    for t in times:
        if t > (c.expires - NOW).total_seconds() / 3600 - cfg.plan_expiry_guard_h:
            continue
        spend = (c.account, h(t), "full")
        base = track.sim(end, planned)
        sim = track.sim(end, [*planned, spend])
        v = sim.consumed - base.consumed
        clears = sim.cleared.get(len(planned), 0.0)
        share = v / clears if clears > 0 else 0.0
        if v >= cfg.plan_min_value_pct and (soon or share >= cfg.credit_min_value_share):
            best = max(best, v)
    return best


@pytest.mark.parametrize("seed", range(40))
def test_property_full_credit(seed):
    rng = random.Random(seed)
    cfg = Config(plan_step_h=0.5)
    accounts = [
        Account(
            n,
            rng.uniform(0, 100),
            h(rng.uniform(1, 167)),
        )
        for n in ("A", "B", "C")[: rng.randint(1, 3)]
    ]
    pace = rng.uniform(0.3, 4)
    exp = rng.uniform(10, 400)
    c = Credit("A", "c", "full", h(exp))
    row = first(plan_credits(accounts, [c], pace, NOW, config=cfg))
    if row["decision"] in ("now", "planned"):
        assert row["value_pct"] >= cfg.plan_min_value_pct
    if row["reason"] == "pool_surplus":
        return
    track = _Track([w for w in (_window(a, False) for a in accounts) if w], pace, None, NOW, cfg)
    end = min(h(cfg.plan_horizon_h), c.expires + timedelta(hours=cfg.week_hours))
    best = _eligible_best(track, c, [], end, [t * 6.0 for t in range(int(exp // 6) + 1)], cfg)
    if exp <= cfg.credit_expiry_margin_h and _eligible_best(track, c, [], end, [0.0], cfg) > 0:
        # inside the margin a now worth the minimum is spent now, whatever a later moment is worth
        assert (row["decision"], row["reason"]) == ("now", "before_expiry")
        return
    if best >= cfg.plan_min_value_pct + 1.0:
        assert row["decision"] in ("now", "planned")
        assert row["value_pct"] >= best - 1.0


def test_r1_tie_set_never_below_the_minimum():
    r = first(plan([Account("A", 100, h(1.0))], [Credit("A", "c", "full", h(3.75))], 8))
    assert r["decision"] == "planned" and r["value_pct"] >= 10.0
    assert off(r) == pytest.approx(2.75, abs=0.25)


def test_r2_candidates_include_other_planned_spends():
    accounts = [Account("A", 100, h(120)), Account("B", 76, h(160)), Account("C", 100, h(18))]
    credits = [Credit("B", "b", "full", h(58)), Credit("A", "a", "full", h(310))]
    out = plan(accounts, credits, 2)["credits"]
    assert out[0]["id"] == "b" and off(out[0]) == pytest.approx(11.5, abs=0.25)
    # 11.5 and 18 tie (97 each): the latest tie before the dry stretch wins (0.5.0, ties later)
    assert off(out[1]) == pytest.approx(18, abs=0.5) and out[1]["value_pct"] > 90


def test_r3_now_is_always_a_candidate():
    accounts = [Account("A", 90, h(150)), Account("B", 10, h(127)), Account("C", 100, h(30))]
    cfg = Config(credit_semantics="restart_window")
    r = first(plan(accounts, [Credit("A", "c", "full", h(390))], 2.7, config=cfg))
    assert r["decision"] == "now" and r["value_pct"] == pytest.approx(r["now_value_pct"], abs=0.1)
    assert r["value_pct"] > 70


def test_r4_let_expire_only_near_expiry():
    acc = [Account("A", 0, h(100))]
    near = first(plan(acc, [full(20)], 0.1))
    far = first(plan(acc, [full(300)], 0.1, mode="on_track"))
    assert (near["decision"], near["reason"]) == ("let_expire", "nothing_to_recover")
    assert (far["decision"], far["reason"]) == ("keep", "pool_fine")
    sacc = [Account("A", 10, h(100), 100, h(100))]
    s = first(plan(sacc, [Credit("A", "s", "secondary", h(300))], 1, secondary_pace=0))
    assert (s["decision"], s["reason"]) == ("keep", "no_secondary_work")
    # 0.5.0 (S3): a zero secondary pace is a keep before any simulation, even near expiry
    s = first(plan(sacc, [Credit("A", "s", "secondary", h(20))], 1, secondary_pace=0))
    assert (s["decision"], s["reason"]) == ("keep", "no_secondary_work")


def test_r5_validation():
    a = [Account("A", 100, h(10))]
    with pytest.raises(ValueError):
        pace_profile([(datetime(2026, 11, 18), "A", 1.0)], NOW)
    for bad in (None, -1.0):
        with pytest.raises(ValueError):
            plan_credits(a, [], bad, NOW)
    with pytest.raises(ValueError):
        plan_credits(a, [], 1.0, NOW, profile=[1.0] * 23)


def test_r5_floor_holds_after_renormalisation():
    cfg = Config(profile_floor=0.3)
    p = pace_profile(_history(5), NOW, cfg)
    assert min(p) >= 0.3 - 1e-9 and sum(p) / 24 == pytest.approx(1.0, abs=1e-9)


def test_r5_increment_spread_over_the_interval():
    # one +6 jump between 02:30 and 04:30 touches hours 2, 3 and 4 (30, 60, 30 minutes)
    base = NOW - timedelta(days=4)
    s = [(base, "A", 0.0), (base + timedelta(hours=2, minutes=30), "A", 0.0)]
    s += [(base + timedelta(hours=4, minutes=30), "A", 6.0), (NOW, "A", 6.0)]
    p = pace_profile(s, NOW)
    assert p[3] == pytest.approx(2 * p[2]) and p[2] == pytest.approx(p[4])


def test_r5_covered_by_lists_full_credits_only():
    acc = [Account("A", 100, h(100), 100, h(100))]
    cs = [Credit("A", "f", "full", h(300)), Credit("A", "s", "secondary", h(310))]
    out = plan(acc, cs, 1.5, secondary_pace=1.0)
    assert out["forecast"]["covered_by"] == ["f"]


def test_r6_second_credit_matches_grid_max():
    cfg = Config(plan_step_h=0.5)
    checked = 0
    for seed in range(40):
        rng = random.Random(1000 + seed)
        accounts = [Account(n, rng.uniform(0, 100), h(rng.uniform(1, 167))) for n in ("A", "B")]
        pace = rng.uniform(0.3, 4)
        e1, e2 = sorted(rng.uniform(10, 400) for _ in range(2))
        c1, c2 = Credit("A", "c1", "full", h(e1)), Credit("B", "c2", "full", h(e2))
        rows = plan_credits(accounts, [c1, c2], pace, NOW, config=cfg)["credits"]
        planned = []
        if rows[0]["planned_at"]:
            planned = [("A", datetime.fromisoformat(rows[0]["planned_at"]), "full")]
        track = _Track(
            [w for w in (_window(a, False) for a in accounts) if w], pace, None, NOW, cfg
        )
        end = min(h(cfg.plan_horizon_h), c2.expires + timedelta(hours=cfg.week_hours))
        if rows[1]["reason"] == "pool_surplus" or e2 <= cfg.credit_expiry_margin_h:
            continue
        times = [t * 6.0 for t in range(int((e2 - 1) // 6) + 1)]
        if planned:
            times.append(_hours_of(planned[0][1]))
        best = _eligible_best(track, c2, planned, end, times, cfg)
        if best >= cfg.plan_min_value_pct + 1.0:
            checked += 1
            assert rows[1]["decision"] in ("now", "planned")
            assert rows[1]["value_pct"] >= best - 1.0
    assert checked > 5


def _hours_of(dt):
    return (dt - NOW).total_seconds() / 3600


# ---- 0.5.0: the smart rules (minimum value, share, ties toward later, switch instead) ----


def acc(name, used, reset_h, sec=None, sec_reset_h=None, **kw):
    return Account(
        name,
        used,
        h(reset_h),
        secondary_pct=sec,
        secondary_reset=None if sec_reset_h is None else h(sec_reset_h),
        **kw,
    )


S1_POOL = [acc("4", 99, 56), acc("2", 83, 86), acc("1", 4, 128), acc("3", 0, 134)]


def test_smart_defaults():
    cfg = Config()
    assert cfg.plan_min_value_pct == 10.0
    assert cfg.credit_expiry_margin_h == 48
    assert cfg.credit_min_value_share == 0.5


def test_low_share_row_carries_value_clears_and_share():
    c = Credit("2", "c", "full", h(493))
    r = first(plan(S1_POOL, [c], 2.5))
    assert (r["decision"], r["reason"]) == ("keep", "low_share")
    assert 0 < r["value_pct"] < 10
    assert r["clears_pct"] == pytest.approx(83, abs=1)
    assert r["share"] is not None and r["share"] < 0.5
    assert r["now_since"] is None


def test_a_value_under_the_minimum_ten_is_never_planned():
    r = first(plan([Account("A", 0, h(96))], [full(300)], 0.6, mode="short"))
    assert (r["decision"], r["reason"]) == ("keep", "low_share")
    assert r["value_pct"] < 10


def test_a_value_of_ten_or_more_but_under_half_of_what_it_clears_is_low_share():
    r = first(plan([acc("A", 80, 60)], [full(60)], 0.5))
    assert (r["decision"], r["reason"]) == ("keep", "low_share")
    assert r["value_pct"] >= 10 and r["clears_pct"] == pytest.approx(80, abs=1)
    assert r["share"] == pytest.approx(r["value_pct"] / r["clears_pct"], abs=0.01)
    assert r["share"] < 0.5


def test_pool_fine_when_the_pool_is_never_dry():
    accounts = [acc("A", 0, 100), acc("B", 0, 120)]
    r = first(plan(accounts, [full(300)], 0.1, mode="on_track"))
    assert (r["decision"], r["reason"]) == ("keep", "pool_fine")
    assert r["clears_pct"] is None and r["share"] is None


def test_no_gain_at_pace_when_the_pool_runs_dry_and_the_credit_cannot_help():
    # restart_window: spending moves the reset a week out, which costs the natural refill
    cfg = Config(credit_semantics="restart_window", plan_step_h=1.0)
    r = first(plan([acc("A", 20, 40)], [full(60)], 2, config=cfg))
    assert (r["decision"], r["reason"]) == ("keep", "no_gain_at_pace")
    assert r["clears_pct"] is None and r["share"] is None


def test_inside_the_margin_a_now_value_of_ten_is_before_expiry_whatever_the_share():
    accounts = [acc("A", 60, 40), acc("B", 99, 66)]
    r = first(plan(accounts, [full(20)], 3))
    assert (r["decision"], r["reason"]) == ("now", "before_expiry")
    assert r["value_pct"] >= 10
    assert r["now_since"] is not None


def test_inside_the_margin_nothing_to_recover_is_let_expire():
    accounts = [acc("A", 60, 40), acc("B", 0, 100)]
    r = first(plan(accounts, [full(20)], 1))
    assert (r["decision"], r["reason"]) == ("let_expire", "nothing_to_recover")


def test_inside_the_margin_a_better_later_moment_is_planned():
    # 44 h to expiry (inside 48): now is worth little, the ceiling at ~20 h is worth more
    # A has 94 points of room: at pace 5 it hits its ceiling at 18.75 h and the pool is dry
    # (B is full) until A's reset; now is worth 5 points, the dry start 98.8
    accounts = [acc("A", 5, 100), acc("B", 99, 120)]
    r = first(plan(accounts, [full(44)], 5))
    assert (r["decision"], r["reason"]) == ("planned", "pool_dry")
    assert off(r) == pytest.approx(18.75, abs=0.01)
    assert r["now_value_pct"] == 5.0 and r["value_pct"] == pytest.approx(98.8, abs=0.1)


def test_ties_go_toward_later_the_s6_picture():
    accounts = [acc("A", 69, 90), acc("B", 89, 300)]
    r = first(plan(accounts, [full(92)], 1))
    assert (r["decision"], r["reason"]) == ("planned", "ceiling_runway")
    assert off(r) == pytest.approx(30, abs=0.5)


def test_a_dry_start_that_is_now_wins():
    accounts = [acc("A", 99, 60), acc("B", 99, 80)]
    r = first(plan(accounts, [Credit("B", "c", "full", h(300))], 3))
    assert (r["decision"], r["reason"]) == ("now", "pool_dry")
    assert r["share"] == pytest.approx(1.0, abs=0.01)


def test_pool_surplus_by_the_mode_passed():
    accounts = [acc("A", 99, 159), acc("B", 0, 10)]
    r = first(plan(accounts, [full(300)], 1, mode="surplus"))
    assert (r["decision"], r["reason"]) == ("keep", "pool_surplus")


def test_pool_surplus_by_the_baseline_week_when_no_mode_is_passed():
    accounts = [acc("A", 99, 159), acc("B", 0, 10)]
    r = first(plan(accounts, [full(300)], 1))
    assert (r["decision"], r["reason"]) == ("keep", "pool_surplus")


def test_pool_surplus_does_not_apply_inside_the_margin():
    accounts = [acc("A", 99, 159), acc("B", 0, 10)]
    r = first(plan(accounts, [full(30)], 1, mode="surplus"))
    assert (r["decision"], r["reason"]) == ("now", "before_expiry")


def sec(exp=2000, **kw):
    return Credit("A", "f", "secondary", h(exp), **kw)


def test_secondary_not_spent_when_the_window_is_under_spent_pct():
    accounts = [acc("A", 4, 120, 5, 120)]
    r = first(plan(accounts, [sec()], 2.5, secondary_pace=2.5))
    assert (r["decision"], r["reason"]) == ("keep", "not_spent")


def test_secondary_no_work_at_pace_zero():
    accounts = [acc("A", 4, 120, 99, 120)]
    r = first(plan(accounts, [sec()], 1, secondary_pace=0))
    assert (r["decision"], r["reason"]) == ("keep", "no_secondary_work")


def test_secondary_switch_instead_when_another_account_has_both_rooms():
    accounts = [acc("A", 10, 100, 99, 100), acc("B", 10, 120, 20, 120)]
    r = first(plan(accounts, [sec()], 1, secondary_pace=2))
    assert (r["decision"], r["reason"]) == ("keep", "switch_instead")


def test_secondary_no_switch_when_the_other_account_has_no_weekly_room():
    accounts = [acc("A", 39, 100, 99, 100), acc("B", 99, 120, 20, 120)]
    r = first(plan(accounts, [sec()], 1, secondary_pace=2))
    assert (r["decision"], r["reason"]) == ("now", "secondary_spent_weekly_room")


def test_secondary_switch_ignores_an_account_without_a_secondary_window():
    accounts = [acc("A", 10, 100, 99, 100), acc("B", 10, 120)]
    r = first(plan(accounts, [sec()], 1, secondary_pace=2))
    assert (r["decision"], r["reason"]) == ("now", "secondary_spent_weekly_room")


def test_secondary_weekly_spent():
    accounts = [acc("A", 95, 100, 99, 100), acc("B", 10, 120, 99, 120)]
    r = first(plan(accounts, [sec()], 1, secondary_pace=2))
    assert (r["decision"], r["reason"]) == ("keep", "weekly_spent")


def test_secondary_now_says_secondary_spent_weekly_room():
    accounts = [acc("A", 39, 100, 99, 100), acc("B", 10, 120, 99, 120)]
    r = first(plan(accounts, [sec()], 1, secondary_pace=2))
    assert (r["decision"], r["reason"]) == ("now", "secondary_spent_weekly_room")


def test_now_since_is_carried_while_the_verdict_holds_and_reset_when_it_changes():
    accounts = [acc("A", 99, 60), acc("B", 99, 80)]
    cred = [Credit("B", "c", "full", h(300))]
    prev_at = (NOW - timedelta(minutes=45)).isoformat()
    prev = [{"account": "B", "id": "c", "decision": "now", "now_since": prev_at}]
    r = first(plan(accounts, cred, 3, previous=prev))
    assert r["now_since"] == prev_at
    r2 = first(plan(accounts, cred, 3, previous=[{**prev[0], "decision": "keep"}]))
    assert r2["now_since"] == NOW.isoformat()
    r3 = first(plan(accounts, cred, 3))
    assert r3["now_since"] == NOW.isoformat()
    r4 = first(plan([acc("A", 0, 100)], [Credit("A", "c", "full", h(300))], 0.1, previous=prev))
    assert r4["now_since"] is None


def test_not_spent_is_not_said_once_the_secondary_reset_has_passed():
    # the window reads 50 but its reset is behind us: it is refilled, the credit is judged on value
    accounts = [acc("A", 39, 100, 50, -5)]
    r = first(plan(accounts, [sec()], 1, secondary_pace=2))
    assert (r["decision"], r["reason"]) == ("planned", "pool_dry")


def test_pick_every_tie_after_the_dry_start_gives_the_earliest():
    vals = {10.0: 50.0, 20.0: 50.0, 30.0: 50.0}
    assert _pick([10.0, 20.0, 30.0], vals, 5.0, CFG) == 10.0


def test_pick_ties_up_to_the_dry_start_give_the_latest_of_them():
    vals = {10.0: 50.0, 20.0: 50.0, 30.0: 50.0}
    assert _pick([10.0, 20.0, 30.0], vals, 25.0, CFG) == 20.0


def test_pick_with_no_dry_stretch_gives_the_latest_tie():
    # a full credit with value but no dry stretch cannot be built (value needs unmet demand), so
    # the rule is pinned on the pick itself
    vals = {10.0: 50.0, 20.0: 49.8, 30.0: 10.0}
    assert _pick([10.0, 20.0, 30.0], vals, None, CFG) == 20.0


def test_pick_dry_start_now_wins_with_a_tied_moment_now():
    vals = {0.0: 50.0, 20.0: 50.0}
    assert _pick([0.0, 20.0], vals, 0.0, CFG) == 0.0


def test_now_since_ignores_a_naive_a_non_string_and_normalises_an_offset():
    accounts = [acc("A", 99, 60), acc("B", 99, 80)]
    cred = [Credit("B", "c", "full", h(300))]

    def since(value):
        prev = [{"account": "B", "id": "c", "decision": "now", "now_since": value}]
        return first(plan(accounts, cred, 3, previous=prev))["now_since"]

    assert since("2026-11-18T23:00:00") == NOW.isoformat()
    assert since(12) == NOW.isoformat()
    assert since("not a date") == NOW.isoformat()
    assert since("2026-11-19T00:30:00+00:00") == NOW.isoformat()  # in the future
    assert since("2026-11-19T00:30:00+01:00") == "2026-11-18T23:30:00+00:00"


def test_each_spend_keeps_its_own_clears_even_at_the_same_moment():
    from quotapilot.plan import _simulate

    wins = [("A", 99.0, h(60)), ("B", 99.0, h(80))]
    spends = [("A", h(0), "full"), ("A", h(0), "full")]
    out = _simulate(wins, 3, NOW, h(100), spends, None, CFG)
    assert out.cleared == {0: 99.0, 1: 0.0}


def test_a_now_within_the_tolerance_reports_the_values_of_its_own_pick():
    # B refills at 0.25 h: spending at 0.25 or now is a tie, the pick is 0.25 (now by tolerance)
    accounts = [acc("A", 99, 60), acc("B", 0, 0.25), acc("C", 90, 60)]
    r = first(plan(accounts, [full(60)], 3, mode="short"))
    assert r["decision"] == "now" and off(r) == pytest.approx(0.25)
    assert r["value_pct"] == pytest.approx(99, abs=0.5) and r["clears_pct"] == pytest.approx(99)
    assert r["share"] == pytest.approx(r["value_pct"] / r["clears_pct"], abs=0.01)
    assert r["now_value_pct"] is not None


def _shared_expiry_pool():
    accounts = [
        Account("A", 100, h(25)),
        Account("B", 60, h(150)),
        Account("C", 100, h(31)),
        Account("D", 99, h(120)),
    ]
    return accounts, [Credit(n, "c", "full", h(64)) for n in "ABCD"]


def test_credits_sharing_one_expiry_are_planned_in_the_order_that_serves_most():
    accounts, credits = _shared_expiry_pool()
    rows = {r["account"]: r for r in plan(accounts, credits, 4.2, mode="short")["credits"]}
    # planned in account order, A takes "now" and C, whose natural reset comes later, is left
    # with a window the pool cannot drain before expiry
    assert rows["C"]["decision"] == "now" and rows["A"]["decision"] == "planned"
    assert all(r["clears_pct"] == pytest.approx(99, abs=0.5) for r in rows.values())
    assert [r["account"] for r in plan(accounts, credits, 4.2, mode="short")["credits"]] == list(
        "ABCD"
    )


def test_an_order_that_serves_no_more_leaves_the_account_order():
    accounts = [Account("A", 100, h(96)), Account("B", 100, h(96))]
    credits = [Credit(n, "c", "full", h(300)) for n in "AB"]
    rows = plan(accounts, credits, 1.5, mode="short")["credits"]
    assert rows[0]["decision"] == "now" and rows[1]["decision"] == "planned"
