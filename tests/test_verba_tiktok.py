"""Verba diária do TikTok: mesmas travas de Meta e Google, sem chamar a API."""
import json
from copy import deepcopy
from unittest.mock import Mock

import pytest

from scripts.ads import tiktok as mod
from scripts.ads import verba


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    t = mod.TikTok("offline")
    doc = dict(campaign_id="9", advertiser_id="7", campaign_name="n", campaign_automation_type="MANUAL",
               is_smart_performance_campaign=False, budget_mode="BUDGET_MODE_DAY", budget_optimize_on=True,
               operation_status="ENABLE", budget=2335.0)
    t._campanha = Mock(side_effect=lambda conta, cid: dict(doc))
    t._gravar = Mock(side_effect=lambda conta, cid, reais: doc.update(budget=reais))
    return t, doc


def lote(**mudar):
    return {"total_aprovado": 1229, "campanhas": [
        {"plataforma": "tiktok", "conta": "7", "id": "9", "nome": "n", "valor": 1229, "valor_atual": 2335, **mudar}]}


def test_previa_nao_grava_e_aprovado_aplica(api, capsys):
    t, doc = api
    verba.executar(lote(), None, None, tiktok=t)
    chave = capsys.readouterr().out.split()[-1]
    t._gravar.assert_not_called()
    verba.executar(lote(), None, None, chave, tiktok=t)
    assert doc["budget"] == 1229
    t._gravar.assert_called_once_with("7", "9", 1229)


@pytest.mark.parametrize("mudanca", [
    {"budget": 2000.0}, {"campaign_name": "outra"}, {"advertiser_id": "8"}, {"operation_status": "DISABLE"},
    {"campaign_automation_type": "UPGRADED_SMART_PLUS"}, {"is_smart_performance_campaign": True},
    {"budget_mode": "BUDGET_MODE_TOTAL"}, {"budget_optimize_on": False}])
def test_mudanca_na_plataforma_bloqueia(api, capsys, mudanca):
    t, doc = api
    verba.executar(lote(), None, None, tiktok=t)
    chave = capsys.readouterr().out.split()[-1]
    doc.update(mudanca)
    with pytest.raises(ValueError):
        verba.executar(lote(), None, None, chave, tiktok=t)
    t._gravar.assert_not_called()


def test_nao_confirmada_vira_erro(api, capsys):
    t, _ = api
    verba.executar(lote(), None, None, tiktok=t)
    chave = capsys.readouterr().out.split()[-1]
    t._gravar.side_effect = None
    with pytest.raises(RuntimeError, match="9"):
        verba.executar(lote(), None, None, chave, tiktok=t)


def test_abaixo_do_minimo(api):
    with pytest.raises(ValueError, match="mínimo"):
        verba.executar(lote(valor=10), None, None, tiktok=api[0])


def test_erro_da_api_vira_excecao(monkeypatch):
    r = Mock(json=lambda: {"code": 40002, "message": "x"})
    monkeypatch.setattr(mod.requests, "request", lambda *a, **k: r)
    with pytest.raises(RuntimeError, match="40002"):
        mod.TikTok("offline")._campanha("7", "9")


def test_agendado_ponta_a_ponta(api, tmp_path, monkeypatch, capsys):
    from scripts import ajustar_verba_lista as job
    t, doc = api
    monkeypatch.setattr(mod, "TikTok", lambda: t)
    p = {**deepcopy(lote()), "aplicar_em": job.hoje_brasilia().isoformat()}
    f = tmp_path / "plano.json"
    f.write_text(json.dumps(p), encoding="utf-8")
    args = ["--arquivo", str(f)]
    assert job.main(args + ["--agendado"]) == 1
    assert job.main(args + ["--dry-run"]) == 0
    p["confirmacao_previa"] = capsys.readouterr().out.split()[-1]
    f.write_text(json.dumps(p), encoding="utf-8")
    assert job.main(args + ["--agendado"]) == 0
    assert doc["budget"] == 1229
