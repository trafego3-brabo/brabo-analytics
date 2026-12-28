"""Código ADxxx reaproveitado na pré-quali e na Captação com peças diferentes (AD174, AD175 e AD182 do PI-JAN-27):
o nome salvo virava o da Captação e a imagem continuava a da pré-quali (28/12/26)."""
import sys
import unicodedata
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).parent.parent / "etl"))  # na frente: src/db sombreia o etl/db.py

import etl_meta_ads as etl  # noqa: E402

CAPT = "[MA][cadastro][captação][quente][principal][PI-JAN-27][28.12.26]"
PQ = "[MA][pré-qualificação][frio][tráfego][imagem][PI-JAN-27][19.12.26]"
NOME_CAPT = "AD175 - Estudio Brabo Toque - PI-JAN-27"
NOME_PQ = "AD175 - PQ - Post X Placa 8,5 mil vagas - PI-JAN-27"


def _insights(ordem):
    linhas = {"capt": ("1", NOME_CAPT, CAPT), "pq": ("2", NOME_PQ, PQ)}
    return pd.DataFrame([dict(zip(("ad_id", "ad_name", "campaign_name"), linhas[o]), lancamento_codigo="PI-JAN-27")
                         for o in ordem])


def test_sem_pq_no_nome_a_captacao_vence_em_qualquer_ordem():
    for ordem in (("capt", "pq"), ("pq", "capt")):
        ads = _insights(ordem).replace(NOME_PQ, "AD175 - Post X Placa - PI-JAN-27")   # sem "PQ" no nome
        df = etl.uma_peca_por_codigo(etl.build_thumbnails_df(ads, {"x": {}}))
        assert df["ad_name"].tolist() == [NOME_CAPT]


def test_so_pre_quali_continua_com_a_peca_dela():
    df = etl.uma_peca_por_codigo(etl.build_thumbnails_df(_insights(("pq",)), {"x": {}}))
    assert df["ad_name"].tolist() == [NOME_PQ]


def test_acao_da_peca():
    assert etl.acao_da_peca(None, NOME_PQ, False) == "completar"
    assert etl.acao_da_peca(NOME_CAPT, NOME_CAPT, True) == "completar"
    assert etl.acao_da_peca(NOME_PQ, NOME_CAPT, True) == "trocar"
    assert etl.acao_da_peca(NOME_CAPT, NOME_PQ, False) == "manter"


def test_acento_decomposto_nao_e_outra_peca():
    nome = "AD174 - Novo estúdio brabo - PI-JAN-27"
    assert etl.acao_da_peca(unicodedata.normalize("NFD", nome), nome, True) == "completar"


def test_endereco_da_imagem_muda_com_a_peca():
    from frontend.db_readers.launches import url_peca_meta

    a, b = (url_peca_meta("PI-JAN-27", "AD175", "image", n) for n in (NOME_PQ, NOME_CAPT))
    assert a != b
    assert a.split("?")[0] == b.split("?")[0] == "/api/meta-creative/PI-JAN-27/AD175/image"


# ── "ADxxx - PQ" no nome separa a peça da pré-quali da peça da Captação ───────────────────────────────────────────────

def test_chave_da_peca_pelo_nome():
    from src.ad_codes import chave_peca

    assert chave_peca("AD175", NOME_PQ) == "AD175-PQ"
    assert chave_peca("AD123", "AD123-PQ - INSS [PI-NOV-26]") == "AD123-PQ"
    assert chave_peca("AD175", NOME_CAPT) == "AD175"
    assert chave_peca("AD300", "AD300 - Aula sobre PQ - PI-JAN-27") == "AD300"
    assert chave_peca("AD300", None) == "AD300"


def test_etl_guarda_as_duas_pecas():
    df = etl.uma_peca_por_codigo(etl.build_thumbnails_df(_insights(("capt", "pq")), {"x": {}}))
    assert dict(zip(df["ad_code"], df["ad_name"])) == {"AD175": NOME_CAPT, "AD175-PQ": NOME_PQ}


def _thumbs(monkeypatch, linhas):
    from frontend.db_readers import launches

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def execute(self, *_): return self
        def fetchall(self): return [(c, n, "t", "i", True, True) for c, n in linhas]

    monkeypatch.setattr(launches, "_get_engine", lambda: type("E", (), {"connect": lambda _s: Conn()})())
    return launches.get_platform_thumbnails("PI-JAN-27")


def test_miniatura_de_cada_etapa(monkeypatch):
    from frontend.db_readers.launches import miniatura

    t = _thumbs(monkeypatch, [("AD175-PQ", NOME_PQ), ("AD175", NOME_CAPT)])
    assert miniatura(t, "AD175", NOME_PQ)["name"] == NOME_PQ
    assert miniatura(t, "AD175", NOME_CAPT)["name"] == NOME_CAPT


def test_miniatura_quando_so_existe_uma_peca(monkeypatch):
    from frontend.db_readers.launches import miniatura

    for codigo in ("AD175", "AD175-PQ"):   # linha antiga (sem sufixo) e linha nova
        t = _thumbs(monkeypatch, [(codigo, NOME_PQ)])
        assert t["AD175"]["name"] == miniatura(t, "AD175", NOME_PQ)["name"] == NOME_PQ


def test_janela_mostra_so_os_arquivos_da_peca(monkeypatch):
    from frontend.services import criativo_midia as cm

    drive = {"nome": NOME_PQ,
             "imagens": [{"kind": "image", "id": "p", "nome": NOME_PQ + " (Feed).png"}],
             "videos": [{"kind": "drive_video", "id": "c", "nome": NOME_CAPT + " (Story).mp4"}]}
    monkeypatch.setattr(cm, "_indexar_drive", lambda _l: {"AD175": drive})
    monkeypatch.setattr(cm, "_meta", lambda _l, _a: None)
    monkeypatch.setattr(cm, "_youtube", lambda _l, _a: None)
    capt, pq = cm._montar("PI-JAN-27", "AD175"), cm._montar("PI-JAN-27", "AD175-PQ")
    assert [i["kind"] for i in capt["itens"]] == ["drive_video"] and capt["nome"].startswith(NOME_CAPT)
    assert [i["kind"] for i in pq["itens"]] == ["image"] and pq["nome"].startswith(NOME_PQ)


def test_janela_de_codigo_so_de_pre_quali_sem_sufixo_continua_abrindo(monkeypatch):
    from frontend.services import criativo_midia as cm

    drive = {"nome": NOME_PQ, "imagens": [{"kind": "image", "id": "p", "nome": NOME_PQ + ".png"}], "videos": []}
    monkeypatch.setattr(cm, "_indexar_drive", lambda _l: {"AD175": drive})
    monkeypatch.setattr(cm, "_meta", lambda _l, _a: None)
    monkeypatch.setattr(cm, "_youtube", lambda _l, _a: None)
    assert len(cm._montar("PI-JAN-27", "AD175")["itens"]) == 1
