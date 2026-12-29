"""etl/acoes_agendadas.py: janela de execução, validação e execução única (sem chamar o Meta)."""
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "etl"))

import acoes_agendadas as aa  # noqa: E402

BR = aa.BRASILIA


def _pedido(executar_em="2026-11-05T22:00", **acao):
    a = {"plataforma": "meta", "id": "120248677678120014", "nome": "AD304", "status": "PAUSED", **acao}
    return {"executar_em": executar_em, "acoes": [a]}


def _pasta(tmp_path, pedidos):
    for nome, conteudo in pedidos.items():
        (tmp_path / nome).write_text(json.dumps(conteudo) if not isinstance(conteudo, str) else conteudo,
                                     encoding="utf-8")
    return tmp_path


class MetaFalso:
    def __init__(self, recusa=()):
        self.status, self.recusa, self.posts = {}, set(recusa), []

    def post(self, id_, **dados):
        self.posts.append(id_)
        if id_ not in self.recusa:
            self.status[id_] = dados["status"]

    def get(self, id_, fields):
        return {"status": self.status.get(id_, "ACTIVE")}


def test_janela(tmp_path):
    pasta = _pasta(tmp_path, {"p.json": _pedido()})
    antes = dt.datetime(2026, 11, 5, 21, 59, tzinfo=BR)
    na_hora = dt.datetime(2026, 11, 5, 22, 0, tzinfo=BR)
    tarde = dt.datetime(2026, 11, 5, 22, aa.JANELA_MIN, tzinfo=BR)
    assert aa.pedidos_na_janela(pasta, antes) == ([], [])
    assert len(aa.pedidos_na_janela(pasta, na_hora)[0]) == 1
    assert aa.pedidos_na_janela(pasta, tarde) == ([], [])


def test_pedido_invalido_na_janela_vira_problema(tmp_path):
    pasta = _pasta(tmp_path, {"g.json": _pedido(plataforma="google"), "s.json": _pedido(status="DELETED"),
                              "i.json": _pedido(id="abc"), "lixo.json": "{nao e json"})
    rodar, problemas = aa.pedidos_na_janela(pasta, dt.datetime(2026, 11, 5, 22, 5, tzinfo=BR))
    assert rodar == [] and len(problemas) == 3


def test_executa_uma_vez_e_confere(tmp_path, monkeypatch):
    monkeypatch.setattr(aa, "_executados", set())
    _pasta(tmp_path, {"p.json": _pedido()})
    monkeypatch.setattr(aa, "PASTA_IMAGEM", tmp_path)
    meta = MetaFalso()
    agora = dt.datetime(2026, 11, 5, 22, 3, tzinfo=BR)
    r1 = aa.rodar_acoes(agora, baixar=False, meta=meta)
    r2 = aa.rodar_acoes(agora + dt.timedelta(minutes=5), baixar=False, meta=meta)
    assert r1["executados"] == ["p.json: 1/1 ok"] and r1["falhas"] == []
    assert r2["executados"] == [] and meta.posts == ["120248677678120014"]


def test_status_que_nao_pegou_vira_falha(tmp_path, monkeypatch):
    monkeypatch.setattr(aa, "_executados", set())
    _pasta(tmp_path, {"p.json": _pedido()})
    monkeypatch.setattr(aa, "PASTA_IMAGEM", tmp_path)
    r = aa.rodar_acoes(dt.datetime(2026, 11, 5, 22, 0, tzinfo=BR), baixar=False,
                       meta=MetaFalso(recusa={"120248677678120014"}))
    assert r["executados"] == ["p.json: 0/1 ok"] and "status lido ACTIVE" in r["falhas"][0]


def test_pedido_do_repositorio_e_valido():
    for f in (aa.PASTA_IMAGEM).glob("*.json"):
        aa.ler_pedido(f)


# ── Google: status de campanha ───────────────────────────────────────────────

class GoogleFalso:
    def __init__(self, campanhas, recusa=()):
        self.c = {k: dict(v) for k, v in campanhas.items()}
        self.recusa, self.mutacoes = set(recusa), []

    def buscar(self, conta, gaql):
        return [{"campaign": {"id": k, "name": v["nome"], "status": v["status"],
                              "advertisingChannelType": v.get("tipo", "DEMAND_GEN")}} for k, v in self.c.items()]

    def mutar(self, conta, recurso, ops):
        for op in ops:
            cid = op["update"]["resourceName"].rsplit("/", 1)[1]
            self.mutacoes.append((cid, op["update"]["status"]))
            if cid not in self.recusa:
                self.c[cid]["status"] = op["update"]["status"]


CONTA = "6482320788"


def _g(**kw):
    return {"plataforma": "google", "conta": CONTA, **kw}


def test_google_valida_formato():
    ok = [_g(id="24675573480", nome="X", status="ENABLED"), _g(campanhas_com=["[captação]", "[PI-JAN-27]"], status="PAUSED")]
    for a in ok:
        aa._validar_google(a)
    ruins = [_g(id="24675573480", status="ENABLED"),                       # sem nome
             _g(id="24675573480", nome="X", status="ACTIVE"),             # status do Meta
             _g(campanhas_com=["[captação]"], status="ENABLED"),          # trecho só pausa
             _g(campanhas_com=["ab"], status="PAUSED"),                   # trecho curto
             {"plataforma": "google", "id": "24675573480", "nome": "X", "status": "PAUSED"}]  # sem conta
    for a in ruins:
        try:
            aa._validar_google(a)
        except ValueError:
            continue
        raise AssertionError(f"deveria recusar {a}")


def test_google_ativa_por_id_e_confere_nome():
    g = GoogleFalso({"1": {"nome": "best quente", "status": "PAUSED"}, "2": {"nome": "best frio", "status": "PAUSED"}})
    falhas, n = aa.executar_google([_g(id="1", nome="best quente", status="ENABLED"),
                                    _g(id="2", nome="nome errado", status="ENABLED")], g)
    assert n == 1 and g.c["1"]["status"] == "ENABLED" and g.c["2"]["status"] == "PAUSED"
    assert len(falhas) == 1 and "não mexi" in falhas[0]


def test_google_pausa_por_trecho_so_as_ativas_e_nao_video():
    g = GoogleFalso({
        "1": {"nome": "[GA][cadastro][captação][quente][principal][PI-JAN-27]", "status": "ENABLED"},
        "2": {"nome": "[GA][cadastro][captação][frio][best-ads][PI-JAN-27]", "status": "ENABLED"},
        "3": {"nome": "[GA][cadastro][captação][frio][renovação][PI-JAN-27]", "status": "PAUSED"},
        "4": {"nome": "[GA][pré-qualificação][frio][PI-JAN-27]", "status": "ENABLED"},
        "5": {"nome": "[GA][cadastro][captação][video][PI-JAN-27]", "status": "ENABLED", "tipo": "VIDEO"},
    })
    falhas, n = aa.executar_google([_g(campanhas_com=["[Captação]", "[PI-JAN-27]"], status="PAUSED")], g)
    assert n == 2 and sorted(c for c, _ in g.mutacoes) == ["1", "2"]
    assert g.c["4"]["status"] == "ENABLED" and g.c["3"]["status"] == "PAUSED"
    assert len(falhas) == 1 and "VIDEO" in falhas[0]


def test_google_status_que_nao_pegou_vira_falha(tmp_path, monkeypatch):
    monkeypatch.setattr(aa, "_executados", set())
    _pasta(tmp_path, {"g.json": {"executar_em": "2026-12-29T23:50", "acoes": [_g(id="24675573480", nome="b", status="ENABLED")]}})
    monkeypatch.setattr(aa, "PASTA_IMAGEM", tmp_path)
    g = GoogleFalso({"24675573480": {"nome": "b", "status": "PAUSED"}}, recusa={"24675573480"})
    r = aa.rodar_acoes(dt.datetime(2026, 12, 29, 23, 52, tzinfo=BR), baixar=False, google=g)
    assert "status lido PAUSED" in r["falhas"][0]
