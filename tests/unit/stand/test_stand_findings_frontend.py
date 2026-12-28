"""Stand finding: the quick planner (1000 ₽ / 30 days) never computed — derived daily budget 33.33 failed the whole-ruble step."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

MODEL = Path(__file__).resolve().parents[3] / "frontend" / "src" / "acquisitionPlannerModel.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
def test_quick_mode_fractional_daily_budget_is_rounded_up_not_rejected():
    script = (f"import('{MODEL.as_uri()}').then(m => {{ const d = m.ACQUISITION_DEFAULTS;"
              " const quick = m.acquisitionPayload({ ...d, daily_budget: d.total_budget / d.target_days });"
              " const exact = m.acquisitionPayload(d);"
              " let bad = null; try { m.acquisitionPayload({ ...d, target_customers: 0 }); } catch (e) { bad = String(e.name); }"
              " console.log(JSON.stringify({ quick: quick.daily_budget, exact: exact.daily_budget, bad })); })")
    out = json.loads(subprocess.run(["node", "--input-type=module", "-e", script], check=True, capture_output=True, text=True).stdout)
    assert out == {"quick": 34, "exact": 100, "bad": "TypeError"}


def test_direct_cabinet_explains_missing_transport_and_hides_connect():
    planner = (MODEL.parent / "AcquisitionPlanner.jsx").read_text(encoding="utf-8")
    assert 'reason?.message === "direct_connection_disabled"' in planner
    assert "не зарегистрирован транспорт исполнителя" in planner
    # Both connection actions must stay unavailable until the load confirms the transport.
    assert 'const [unavailable, setUnavailable] = useState(true)' in planner
    assert 'const fresh=await direct.load();if(sequence!==directLoadSequence.current)return;setView(fresh);setUnavailable(false)' in planner
    assert 'setUnavailable(true); setView(null)' in planner
    assert 'if (unavailable || !view?.action) return' in planner
    assert 'if (unavailable || pending) return' in planner
    assert 'if (unavailable || connecting || !pending) return' in planner
    assert '{!unavailable && !pending ? <button type="button" className="ghost" onClick={connect}>Подключить кабинет</button> : null}' in planner
    assert 'disabled={unavailable || !login.trim() || connecting} onClick={complete}' in planner
