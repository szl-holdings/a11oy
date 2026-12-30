# SPDX-License-Identifier: Apache-2.0
"""Services: deterministic synthetic heat-equation code verification.

No measurements, physical validation, training, signatures or release authority.
Inspired by PDEBench's error metrics and PDE-Refiner's weak-mode analysis.
Only fixed-size, CPU-only fixtures run. No data or parameters enter from HTTP.
"""
from functools import lru_cache
import hashlib
import json
import math

KAPPA, T = 0.1, 0.1
GRIDS, CFLS = (32, 64, 128), (0.1, 0.3)
DECLARATION = (
    b"source heatA is Synthetic\nsource heatB is Synthetic\n"
    b"join verification from heatA and heatB\nshow verification\n"
)
QUARTET_REVISION = "21335f18c94a059242262dd3dd2b80aebf4102b4"
QUARTET_GRAPH_SHA256 = "4faf100da42a01e2b28621fb8d01b83cfa6777884cd8bae01d79078b7eaf8d90"


def analytic(n, t, include_weak=True):
    """Independent endpoint integral of the exact cell averages."""
    a = math.exp(-4 * math.pi**2 * KAPPA * t)
    b = 0.02 * math.exp(-36 * math.pi**2 * KAPPA * t) if include_weak else 0.0
    return [
        1 + a * n * (math.cos(2*math.pi*j/n) - math.cos(2*math.pi*(j+1)/n))/(2*math.pi)
        + b * n * (math.sin(6*math.pi*(j+1)/n) - math.sin(6*math.pi*j/n))/(6*math.pi)
        for j in range(n)
    ]


def _mode(n, k):
    return [math.sin(math.pi*k/n)/(math.pi*k/n) *
            (math.sin if k == 1 else math.cos)(2*math.pi*k*(j+0.5)/n)
            for j in range(n)]


def _coefficient(u, k):
    n = len(u)
    return complex(math.fsum((x-1)*math.cos(2*math.pi*k*j/n) for j,x in enumerate(u)),
                   -math.fsum((x-1)*math.sin(2*math.pi*k*j/n) for j,x in enumerate(u)))/n


def diagnostics(u, exact):
    if len(u) != len(exact) or len(u) < 8:
        raise ValueError("field shape")
    if not all(math.isfinite(x) for v in (u,exact) for x in v):
        raise ValueError("nonfinite field")
    errors = {}
    for k in (1,3):
        a,b = _coefficient(exact,k),_coefficient(u,k)
        if abs(a) < 1e-12:
            raise ValueError("reference mode unavailable")
        errors[f"mode{k}_relative"] = abs(b-a)/abs(a)
    errors["field_relative_l2"] = math.sqrt(math.fsum((x-y)**2 for x,y in zip(u,exact)) /
                                             math.fsum((y-1)**2 for y in exact))
    errors["mass_error"] = abs(math.fsum(u)/len(u)-1)
    return errors


def _accept(errors):
    return (errors["mass_error"] <= 1e-12 and errors["field_relative_l2"] <= 0.02
            and max(errors["mode1_relative"], errors["mode3_relative"]) <= 0.02)


def solve(n, target):
    """Bounded forward Euler, with independent exact and discrete references."""
    if n not in GRIDS or target not in CFLS:
        raise ValueError("unsupported fixture")
    m1,m3 = _mode(n,1), _mode(n,3)
    u = [1 + a + 0.02*b for a,b in zip(m1,m3)]
    steps = math.ceil(KAPPA*T*n*n/target)
    r = KAPPA*T*n*n/steps
    drift = extrema = discrete_error = 0.0
    initial_error = max(abs(x-y) for x,y in zip(u,analytic(n,0)))
    snapshots = []
    for step in range(1,steps+1):
        flux = [u[(i+1)%n]-u[i] for i in range(n)]
        v = [u[i]+r*(flux[i]-flux[i-1]) for i in range(n)]
        drift = max(drift,abs(math.fsum(v)/n-1))
        extrema = max(extrema,max(v)-max(u),min(u)-min(v))
        u = v
        if step in (steps//2,steps):
            t = step*T/steps
            d1 = (1-4*r*math.sin(math.pi/n)**2)**step
            d3 = (1-4*r*math.sin(3*math.pi/n)**2)**step
            discrete = [1+d1*a+0.02*d3*b for a,b in zip(m1,m3)]
            discrete_error = max(discrete_error,max(abs(x-y) for x,y in zip(u,discrete)))
            exact = analytic(n,t)
            snapshots.append(dict(t=t,**diagnostics(u,exact)))
    # Use the observed numerical mode, not the predicted amplification.
    measured_amplitude = math.fsum((x-1)*s for x,s in zip(u,m1))/math.fsum(s*s for s in m1)
    signed_error = measured_amplitude-math.exp(-4*math.pi**2*KAPPA*T)
    return dict(n=n,steps=steps,cfl=r,peak_mass_drift=drift,extrema_violation=extrema,
                discrete_oracle_error=discrete_error,initial_error=initial_error,
                signed_amplitude_error=signed_error,snapshots=snapshots)


def _controls():
    exact = analytic(128,T)
    mutants = {"shift":exact[1:]+exact[:1],"weak_mode_removed":analytic(128,T,False),
               "stale":analytic(128,0),"mass_offset":[x+0.001 for x in exact]}
    return {name:dict(rejected=not _accept(e),metrics=e)
            for name,u in mutants.items() for e in [diagnostics(u,exact)]}


def numerical_report():
    lanes = []
    for target in CFLS:
        rows = [solve(n,target) for n in GRIDS]
        errors = [row["snapshots"][-1]["field_relative_l2"] for row in rows]
        orders = [math.log2(a/b) for a,b in zip(errors,errors[1:])]
        checks = {
            "order": all(1.8<=p<=2.2 for p in orders),
            "conservation": all(row["peak_mass_drift"]<=1e-12 for row in rows),
            "monotonicity": all(row["extrema_violation"]<=1e-12 for row in rows),
            "independent_initial": all(row["initial_error"]<=1e-12 for row in rows),
            "discrete_oracle": all(row["discrete_oracle_error"]<=1e-11 for row in rows),
            "stable": all(0<row["cfl"]<=target+1e-14 for row in rows),
            "signed_mode": all(row["signed_amplitude_error"]*(1 if target<1/6 else -1)>0 for row in rows),
            "fine_snapshots": all(_accept(s) for s in rows[-1]["snapshots"]),
        }
        lanes.append(dict(cfl_target=target,final_order=orders[-1],orders=orders,rows=rows,
                          peak_mass_drift=max(r["peak_mass_drift"] for r in rows),checks=checks))
    controls = _controls()
    rejected = sum(x["rejected"] for x in controls.values())
    passed = all(all(x["checks"].values()) for x in lanes) and rejected==len(controls)
    return dict(schema="szl.heat.verification.v2",scope="SYNTHETIC_CODE_VERIFICATION",
                passed=passed,lanes=lanes,controls=controls,controls_total=len(controls),
                controls_rejected=rejected,production_authority=False,
                quartet_status="PROPOSAL_ONLY",quartet_reference={
                    "source_revision":QUARTET_REVISION,"graph_sha256":QUARTET_GRAPH_SHA256,
                    "scope":"reference only; no Quartet execution or promotion"})


def _canonical(report):
    return json.dumps(report,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


@lru_cache(maxsize=1)
def report_bytes():
    """Fixed numerical experiment once per process; no GET-side receipt writes."""
    return _canonical(numerical_report())


def payload():
    from a11oy_willay_static_adapter import check_declaration
    raw = report_bytes()
    out = json.loads(raw)
    static = check_declaration(DECLARATION)
    valid = (static.get("status")=="STATIC_CHECKED_UNQUALIFIED" and
             static.get("outputs")==[{"id":"verification","source_labels":["Synthetic"],
                                      "contains_unavailable":False}] and
             all(static.get(k) is False for k in
                 ("measurement_verified","proof_verified","production_authority")) and
             static.get("checker_binding")=="PINNED_LOCAL_BYTES")
    out["willay_status"] = static.get("status","UNAVAILABLE")
    out["willay_static_check"] = static
    out["numerical_sha256"] = hashlib.sha256(raw).hexdigest()
    out["passed"] = out["passed"] and valid
    return out
