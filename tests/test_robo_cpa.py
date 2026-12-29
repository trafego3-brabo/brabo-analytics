"""etl/robo_cpa.py: regra CPA-4, travas e garantia de que o robô só lê (sem chamar o Google)."""
import datetime as dt
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "etl"))

import robo_cpa as rc  # noqa: E402

CAMP = "[GA][cadastro][captação][quente][principal][PI-JAN-27][28.12.26]"
LIVRES = [str(i) for i in range(200) if not rc.grupo_de_comparacao(str(i))]
COMPARACAO = next(str(i) for i in range(200) if rc.grupo_de_comparacao(str(i)))


def em(h, m=30, dia=30):
    return dt.datetime(2026, 12, dia, h, m, tzinfo=rc.BRASILIA)


def g(i=0, alvo=6.0, custo=200.0, conv=20, camp=CAMP, gid=None):
    return rc.Grupo(gid or LIVRES[i], f"G{i}", "c1", camp, alvo, custo, conv)


def um(rodada, agora, grupos, mudancas=()):
    ds, aviso = rc.decidir(rodada, grupos, list(mudancas), agora)
    return ds[0] if ds else None, aviso


# campanha a CPA 10: caro = 15, barato = 7,5 (300/20 e 300/40)
CARO, BARATO = dict(custo=300.0, conv=20), dict(custo=300.0, conv=40)


def test_acima_da_campanha_baixa_8_por_cento():
    d, _ = um("meio_dia", em(11), [g(0, **CARO), g(1, **BARATO)])
    assert (d.acao, d.novo) == ("baixar", 5.52)


def test_abaixo_da_campanha_sobe_7_por_cento_as_11h30():
    d, _ = um("meio_dia", em(11), [g(0, **BARATO), g(1, **CARO)])
    assert (d.acao, d.novo) == ("subir", 6.42)


@pytest.mark.parametrize("rodada,h", [("manha", 8), ("noite", 18)])
def test_manha_e_noite_nao_sugerem_subir(rodada, h):
    d, _ = um(rodada, em(h), [g(0, **BARATO), g(1, **CARO)])
    assert d.acao == "manter" and "CPA-4 pede subir" in d.motivo


def test_perto_da_campanha_nao_mexe():
    assert um("meio_dia", em(11), [g(0), g(1)])[0].acao == "manter"


def test_madrugada_pede_20_mas_o_limite_do_dia_segura_em_15():
    d, _ = um("madrugada", em(23), [g()])
    assert (d.acao, d.novo) == ("baixar", 5.1)


def test_madrugada_nao_sugere_se_alguem_mexeu_na_ultima_hora():
    ds, aviso = rc.decidir("madrugada", [g()], [rc.Mudanca(em(22, 45), "fulano", "cpa", "c1", "x")], em(23))
    assert ds == [] and "fulano" in aviso


def test_madrugada_sugere_se_a_ultima_mexida_foi_as_18h30():
    assert um("madrugada", em(23), [g()], [rc.Mudanca(em(18), "fulano", "cpa", "c1", LIVRES[0], 6.0)])[0].acao == "baixar"


def test_limite_do_dia_conta_do_alvo_que_valia_a_meia_noite():
    # 0h em 6,00; já está em 5,20. Limite de 15% = 5,10, não 8% sobre 5,20 (4,78).
    d, _ = um("noite", em(18), [g(0, alvo=5.2, **CARO), g(1, **BARATO)],
              [rc.Mudanca(em(9), "x", "cpa", "c1", LIVRES[0], 6.0)])
    assert d.novo == 5.1


def test_mudanca_de_ontem_nao_vira_base_do_dia():
    d, _ = um("noite", em(18), [g(0, **CARO), g(1, **BARATO)],
              [rc.Mudanca(em(20, dia=29), "x", "cpa", "c1", LIVRES[0], 9.0)])
    assert d.novo == 5.52


def test_no_limite_do_dia_nao_mexe_mais():
    d, _ = um("noite", em(18), [g(0, alvo=5.1, **CARO), g(1, **BARATO)],
              [rc.Mudanca(em(9), "x", "cpa", "c1", LIVRES[0], 6.0)])
    assert d.acao == "manter"


def test_piso_e_teto_do_produto():
    d, _ = um("meio_dia", em(11), [g(0, alvo=4.1, **CARO), g(1, **BARATO)])
    assert d.novo == 4.0
    d, _ = um("meio_dia", em(11), [g(0, alvo=8.9, **BARATO), g(1, **CARO)])
    assert d.novo == 9.0


def test_travas_de_conversao_descanso_verba_e_comparacao():
    outro = g(1, **BARATO)
    assert "15 conversões" in um("noite", em(18), [g(0, custo=300, conv=14), outro])[0].motivo
    assert "CPA desejado mudou" in um("noite", em(18), [g(0, **CARO), outro],
                                      [rc.Mudanca(em(17), "x", "cpa", "c1", LIVRES[0], 6.0)])[0].motivo
    assert "verba" in um("noite", em(18), [g(0, **CARO), outro], [rc.Mudanca(em(17), "x", "verba", "c1")])[0].motivo
    assert um("noite", em(18), [g(0, gid=COMPARACAO, **CARO), outro])[0].motivo == "grupo de comparação"


def test_lancamento_sem_limites_nao_mexe():
    d, _ = um("noite", em(18), [g(0, camp="[GA][captação][BV-26]", **CARO), g(1, **BARATO)])
    assert d.acao == "manter" and "piso e teto" in d.motivo


def test_grupo_sem_conversao_nao_quebra():
    assert um("noite", em(18), [g(0, conv=0)])[0].acao == "manter"


def test_janela_so_tem_hora_fechada_e_manha_comeca_ontem_as_18h():
    assert rc.janela("noite", em(18)) == (em(0, 0), em(18, 0))
    assert rc.janela("manha", em(8)) == (em(18, 0, dia=29), em(8, 0))


def buscar_falso(consultas):
    def buscar(conta, gaql):
        consultas.append(gaql)
        if conta != "6482320788":
            return []
        camp = {"id": "c1", "name": CAMP}
        if "FROM change_event" in gaql:
            return [{"campaign": {"id": "c1"}, "changeEvent": {
                "changeDateTime": "2026-12-30 09:00:01.123", "userEmail": "a@b.c", "changedFields": "targetCpaMicros",
                "adGroup": f"customers/1/adGroups/{LIVRES[0]}", "oldResource": {"adGroup": {"targetCpaMicros": "6000000"}}}}]
        if "metrics" in gaql:
            return [{"adGroup": {"id": i}, "campaign": camp, "segments": {"date": "2026-12-30", "hour": h},
                     "metrics": {"costMicros": str(c * 10**6), "conversions": n}}
                    for i, h, c, n in ((LIVRES[0], 10, 300, 20), (LIVRES[1], 10, 300, 40), (LIVRES[0], 18, 999, 0))]
        return [{"campaign": camp, "adGroup": {"id": i, "name": "Grupo", "effectiveTargetCpaMicros": "5500000"}}
                for i in LIVRES[:2]]
    return buscar


def test_rodada_completa_le_calcula_e_avisa(monkeypatch):
    monkeypatch.delenv("ROBO_CPA_DESLIGADO", raising=False)
    consultas, enviados = [], []
    rc.rodar("noite", em(18), buscar_falso(consultas), enviados.append)
    assert len(enviados) == 1                               # conta sem captação não gera mensagem
    assert "R$ 5,50 → *R$ 5,10*" in enviados[0]             # base 6,00 da 0h; hora 18 (aberta) ficou de fora
    assert "Nada foi alterado" in enviados[0]
    assert all(q.startswith("SELECT") for q in consultas)


def test_desligar_por_variavel(monkeypatch):
    monkeypatch.setenv("ROBO_CPA_DESLIGADO", "1")
    assert rc.rodar("noite", em(18), lambda *a: pytest.fail("não devia ler"), print) == []


def test_falha_numa_conta_vira_erro(monkeypatch):
    monkeypatch.delenv("ROBO_CPA_DESLIGADO", raising=False)

    def buscar(*a):
        raise ValueError("cota")
    with pytest.raises(RuntimeError, match="cota"):
        rc.rodar("noite", em(18), buscar, print)


def test_modulo_nao_tem_como_gravar():
    fonte = Path(rc.__file__).read_text(encoding="utf-8")
    assert not re.search(r"mutar|:mutate|definir_|\.post\((?!url)", fonte)


def test_mensagem_longa_e_dividida():
    ps = rc.partes("\n".join("x" * 100 for _ in range(100)))
    assert len(ps) > 1 and all(len(p) <= rc.MAX_CHAT for p in ps)
