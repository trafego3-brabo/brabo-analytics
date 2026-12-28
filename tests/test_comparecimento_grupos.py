from frontend.db_readers.whatsapp_groups import comparecimento_grupos


def test_soma_normal_e_vip_sobre_cadastrados():
    r = comparecimento_grupos(200, {"normal": {"total_limpo": 90}, "vip": {"total_limpo": 10}}, 80)
    assert r == {"cadastrados": 200, "dentro": 100, "taxa": 50.0, "pico": 100}


def test_pico_maior_que_o_atual_e_mantido():
    assert comparecimento_grupos(200, {"normal": {"total_limpo": 50}}, 120)["pico"] == 120


def test_sem_taxa_quando_ha_mais_gente_que_cadastros_ou_sem_cadastro():
    contagem = {"normal": {"total_limpo": 1325}}
    assert comparecimento_grupos(55, contagem)["taxa"] is None
    assert comparecimento_grupos(0, contagem)["taxa"] is None
    assert comparecimento_grupos(None, contagem)["taxa"] is None


def test_sem_contagem():
    assert comparecimento_grupos(100, {}) is None
    r = comparecimento_grupos(100, {}, 60)
    assert (r["dentro"], r["taxa"], r["pico"]) == (None, None, 60)
