import pandas as pd
import pytest

from logica_panorama import (
    classificar_aging,
    comprador_por_usuario,
    filtrar_busca,
    normalizar_criticidade,
    pedidos_fechados_por_mes,
    periodo_fechamento,
    processar_panorama,
)


# --- classificar_aging --------------------------------------------------------
# limites: EMERGENCIAL=3 dias, ROTINEIRA=15 dias, padrão (outra/"")=15 dias.
# Regra: dias > limite => "Fora do Prazo"; dias >= limite*0.7 => "Atenção";
# senão => "No Prazo".

@pytest.mark.parametrize(
    "criticidade, dias, esperado",
    [
        ("ROTINEIRA", 16, "Fora do Prazo"),   # 16 > 15
        ("ROTINEIRA", 15, "Atenção"),          # 15 >= 15*0.7=10.5, não > 15
        ("ROTINEIRA", 11, "Atenção"),          # 11 >= 10.5
        ("ROTINEIRA", 10, "No Prazo"),         # 10 < 10.5
        ("EMERGENCIAL", 4, "Fora do Prazo"),   # 4 > 3
        ("EMERGENCIAL", 3, "Atenção"),         # 3 >= 3*0.7=2.1, não > 3
        ("EMERGENCIAL", 2, "No Prazo"),        # 2 < 2.1
        ("", 16, "Fora do Prazo"),              # sem criticidade -> limite padrão 15
        ("", 10, "No Prazo"),
        ("emergencial", 4, "Fora do Prazo"),   # case-insensitive
    ],
)
def test_classificar_aging_limites_por_criticidade(criticidade, dias, esperado):
  row = {"CRITICIDADE": criticidade, "Days": dias}
  assert classificar_aging(row) == esperado


def test_classificar_aging_aceita_nome_de_coluna_alternativo():
  row = {"OUTRA_COL": "ROTINEIRA", "Days": 20}
  assert classificar_aging(row, col_criticidade="OUTRA_COL") == "Fora do Prazo"


# --- periodo_fechamento ---------------------------------------------------------
# Ciclo de fechamento: dia 26 do mês anterior até o dia 25 do mês.

@pytest.mark.parametrize(
    "data, esperado",
    [
        ("2026-09-01", "2026-09"),
        ("2026-09-25", "2026-09"),   # último dia do ciclo de set
        ("2026-09-26", "2026-10"),   # primeiro dia do ciclo de out
        ("2026-08-26", "2026-09"),
        ("2026-12-26", "2027-01"),   # virada de ano
        ("2025-12-31", "2026-01"),
    ],
)
def test_periodo_fechamento_ciclo_26_a_25(data, esperado):
  resultado = periodo_fechamento(pd.Series(pd.to_datetime([data])))
  assert str(resultado.iloc[0]) == esperado


# --- processar_panorama --------------------------------------------------------
# Data base fixa usada em todos os cenários - hoje = 13/09/2026.
HOJE = pd.Timestamp("2026-09-13")


def _df_solicitacoes():
  # DATA EMISSAO como string "DD/MM/AAAA" - é o formato que realmente
  # circula pelo Google Sheets/export neste projeto (ver observação sobre
  # pd.to_datetime(..., dayfirst=True) mais abaixo, no teste dedicado).
  return pd.DataFrame(
      {
          "SOLICITAÇÃO": ["100001", "100002", "100003", "100004", "100005", "100005", "100006", "100007", "100008"],
          "CENTRO DE CUSTO": ["1225", "9999", "1238", "1232", "1225", "1225", "1225", "1225", "1225"],
          "DATA EMISSAO": [
              "01/08/2026",  # A: 43 dias atrás
              "10/09/2026",  # B: 3 dias atrás
              "01/09/2026",  # C: 12 dias atrás
              "01/09/2026",  # D: 12 dias atrás
              "20/08/2026",  # E: 24 dias atrás
              "20/08/2026",  # F: 24 dias atrás (mesma SC de E, item diferente)
              "01/08/2026",  # G: 43 dias atrás - seria "Fora do Prazo" se o fix não funcionasse
              "01/08/2026",  # H: idem
              "01/08/2026",  # I: idem
          ],
          "PEDIDO": ["", "", "4500123", "", "", "", "", "", ""],
          "STATUS": ["", "", "", "REJEITADO", "", "", "ATENDIDA", "REJEITADA", "PEDIDO GERADO"],
          "PRODUTO": ["P1", "P2", "P3", "P4", "P5", "P5b", "P6", "P7", "P8"],
      }
  )


def _df_criticidade():
  return pd.DataFrame(
      {
          "Solicitacao": ["100001", "100002", "100003", "100005"],
          "Criticidade": ["EMERGENCIAL", "ROTINEIRA", "ROTINEIRA", "ROTINEIRA"],
          # SC 100004 fica de fora de propósito -> Criticidade "" (não
          # entra nos gauges/SLA de Rotineira/Emergencial).
      }
  )


def _df_pedidos():
  # SC 100002 / PRODUTO P2 tem "baixa" na aba Pedidos mesmo com a célula
  # PEDIDO da própria Solicitação ainda vazia - Pedido Gerado é Atendida
  # sempre, é o mesmo comportamento que atualizar_pendencias_abertas.py
  # também respeita.
  return pd.DataFrame({"SOLICITAÇÃO": ["100002"], "PRODUTO": ["P2"]})


@pytest.fixture
def resultado():
  return processar_panorama(_df_solicitacoes(), _df_criticidade(), _df_pedidos(), HOJE)


def test_comprador_responsavel_mapeado_por_centro_de_custo(resultado):
  df = resultado["df"]
  mapa = dict(zip(df["SOLICITAÇÃO"], df["Comprador_Resp"]))
  assert mapa["100001"] == "Sílvio"   # CC 1225 mapeado
  assert mapa["100003"] == "Ednilson"  # CC 1238 mapeado
  assert mapa["100002"] == "Dayana"    # CC 9999 não mapeado -> cai pra Dayana


def test_tem_pedido_via_propria_celula_e_via_aba_pedidos(resultado):
  df = resultado["df"]
  tem_pedido = dict(zip(df["SOLICITAÇÃO"] + df["PRODUTO"], df["Tem_Pedido"]))
  assert bool(tem_pedido["100003P3"]) is True  # pedido na própria linha
  assert bool(tem_pedido["100002P2"]) is True  # pedido só na aba Pedidos
  assert bool(tem_pedido["100001P1"]) is False  # sem pedido em lugar nenhum


def test_status_fechado_manual_e_atendidas_por_pedido(resultado):
  df = resultado["df"]
  status = dict(zip(df["SOLICITAÇÃO"] + df["PRODUTO"], df["Status_Detalhado"]))
  assert status["100004P4"] == "Atendidas"  # REJEITADO -> fora do backlog
  assert status["100003P3"] == "Atendidas"  # pedido próprio
  assert status["100002P2"] == "Atendidas"  # pedido via aba Pedidos


def test_status_legenda_totvs_fecha_mesmo_sem_pedido(resultado):
  # ATENDIDA/REJEITADA/PEDIDO GERADO vem do import de Solicitações via
  # Legenda do Totvs (repo consulta-parente-andrade) - fecham a Solicitação
  # mesmo com a célula PEDIDO desta linha vazia (caso real, 2026-09-30: SC
  # 140492/140496, Totvs confirma atendida mas o Num. Pedido não voltou
  # nessa linha do relatório de SC).
  df = resultado["df"]
  status = dict(zip(df["SOLICITAÇÃO"] + df["PRODUTO"], df["Status_Detalhado"]))
  assert status["100006P6"] == "Atendidas"  # STATUS=ATENDIDA, sem Pedido
  assert status["100007P7"] == "Atendidas"  # STATUS=REJEITADA, sem Pedido
  assert status["100008P8"] == "Atendidas"  # STATUS=PEDIDO GERADO, sem Pedido


def test_aging_classifica_itens_em_aberto_por_criticidade(resultado):
  df = resultado["df"]
  status = dict(zip(df["SOLICITAÇÃO"] + df["PRODUTO"], df["Status_Detalhado"]))
  # A: Emergencial, 43 dias > 3 -> Fora do Prazo
  assert status["100001P1"] == "Fora do Prazo"
  # E/F: Rotineira, 24 dias > 15 -> Fora do Prazo
  assert status["100005P5"] == "Fora do Prazo"
  assert status["100005P5b"] == "Fora do Prazo"


def test_totais_do_backlog_em_aberto(resultado):
  # Em aberto: A, E, F (100001, 100005 x2) = 3 linhas, 2 SCs únicas.
  assert resultado["total_linhas_aberto"] == 3
  assert resultado["total_sc_unicas_aberto"] == 2
  # Nenhum item em aberto tem pedido (por definição - ver processar_panorama).
  assert resultado["sem_pedido_total"] == 3


def test_sla_medio_geral_rotineira_e_emergencial(resultado):
  # Emergencial em aberto: só A (01/08 -> 13/09). Emergencial conta dias ÚTEIS:
  # 30 dias de semana menos o feriado de 07/09 = 29 (corridos seriam 43).
  assert resultado["sla_geral_emg"] == 29
  # Rotineira em aberto: E e F, 24 dias cada -> média 24.
  assert resultado["sla_geral_rot"] == 24


def test_snapshot_por_comprador(resultado):
  snap = resultado["snapshot_atual"]
  assert snap["total_scs_aberto"] == 2
  assert snap["total_linhas_aberto"] == 3
  assert snap["sem_pedido_total"] == 3

  # Sílvio (CC 1225) tem 3 linhas em aberto (100001, 100005x2) + 3 linhas
  # fechadas via Legenda do Totvs (100006/100007/100008, ver
  # test_status_legenda_totvs_fecha_mesmo_sem_pedido) = 6 no total.
  assert snap["compradores"]["Sílvio"] == {"total": 6, "sem_pedido": 3, "comprados": 0}
  assert snap["compradores"]["Ednilson"] == {"total": 2, "sem_pedido": 0, "comprados": 1}
  assert snap["compradores"]["Dayana"] == {"total": 1, "sem_pedido": 0, "comprados": 1}


def test_processar_panorama_nao_muta_o_dataframe_original():
  df_original = _df_solicitacoes()
  colunas_antes = list(df_original.columns)
  processar_panorama(df_original, _df_criticidade(), _df_pedidos(), HOJE)
  assert list(df_original.columns) == colunas_antes


# --- casos de borda: vazio / None / NaN ---------------------------------------

def test_processar_panorama_sem_criticidade_cadastrada():
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["200001"],
          "CENTRO DE CUSTO": ["1225"],
          "DATA EMISSAO": ["01/09/2026"],
          "PEDIDO": [""],
          "STATUS": [""],
          "PRODUTO": ["X1"],
      }
  )
  df_criticidade_vazio = pd.DataFrame(columns=["Solicitacao", "Criticidade"])
  df_pedidos_vazio = pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])

  resultado = processar_panorama(df, df_criticidade_vazio, df_pedidos_vazio, HOJE)

  assert resultado["df"]["CRITICIDADE"].iloc[0] == ""
  # Sem Rotineira/Emergencial no backlog -> SLA geral fica 0 (nan tratado).
  assert resultado["sla_geral_rot"] == 0
  assert resultado["sla_geral_emg"] == 0


def test_processar_panorama_criticidade_normaliza_caixa_e_espacos():
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["400001", "400002", "400003"],
          "CENTRO DE CUSTO": ["1225", "1225", "1225"],
          "DATA EMISSAO": ["01/09/2026"] * 3,
          "PEDIDO": ["", "", ""],
          "STATUS": ["", "", ""],
          "PRODUTO": ["Y1", "Y2", "Y3"],
          "CRITICIDADE": ["", "", "emergencial "],
      }
  )
  df_criticidade = pd.DataFrame(
      {
          "Solicitacao": ["400001", "400002"],
          "Criticidade": ["Rotineira", " ROTINEIRA"],
      }
  )
  df_pedidos_vazio = pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])

  resultado = processar_panorama(df, df_criticidade, df_pedidos_vazio, HOJE)

  assert list(resultado["df"]["CRITICIDADE"]) == ["ROTINEIRA", "ROTINEIRA", "EMERGENCIAL"]


def test_processar_panorama_cotacao_vem_direto_da_propria_aba_solicitacoes():
  # COTAÇÃO já é uma coluna pronta na aba Solicitacoes (não vem de join
  # com nenhuma outra aba) - nem toda Solicitação teve cotação aberta,
  # então fica "" quando a célula está vazia.
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["200001", "200002"],
          "CENTRO DE CUSTO": ["1225", "1225"],
          "DATA EMISSAO": ["01/09/2026", "01/09/2026"],
          "COTAÇÃO": ["019895", ""],
          "PEDIDO": ["", ""],
          "STATUS": ["", ""],
          "PRODUTO": ["X1", "X2"],
      }
  )
  df_criticidade_vazio = pd.DataFrame(columns=["Solicitacao", "Criticidade"])
  df_pedidos_vazio = pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])

  resultado = processar_panorama(df, df_criticidade_vazio, df_pedidos_vazio, HOJE)

  assert resultado["df"]["COTAÇÃO"].iloc[0] == "019895"
  assert resultado["df"]["COTAÇÃO"].iloc[1] == ""


def test_processar_panorama_cotacao_completa_com_zero_a_esquerda_ate_6_digitos():
  # Cotação sempre tem 6 dígitos - quando a célula virou número real (em
  # vez de texto) o zero à esquerda se perde e/ou sobra ".0" de float.
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["200004", "200005", "200006"],
          "CENTRO DE CUSTO": ["1225", "1225", "1225"],
          "DATA EMISSAO": ["01/09/2026", "01/09/2026", "01/09/2026"],
          "COTAÇÃO": ["21227.0", "787", "019895"],
          "PEDIDO": ["", "", ""],
          "STATUS": ["", "", ""],
          "PRODUTO": ["X4", "X5", "X6"],
      }
  )
  df_criticidade_vazio = pd.DataFrame(columns=["Solicitacao", "Criticidade"])
  df_pedidos_vazio = pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])

  resultado = processar_panorama(df, df_criticidade_vazio, df_pedidos_vazio, HOJE)

  assert list(resultado["df"]["COTAÇÃO"]) == ["021227", "000787", "019895"]


def test_processar_panorama_sem_coluna_cotacao_na_planilha():
  # Planilha antiga/sem essa coluna ainda - não deve quebrar, só fica "".
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["200003"],
          "CENTRO DE CUSTO": ["1225"],
          "DATA EMISSAO": ["01/09/2026"],
          "PEDIDO": [""],
          "STATUS": [""],
          "PRODUTO": ["X3"],
      }
  )
  df_criticidade_vazio = pd.DataFrame(columns=["Solicitacao", "Criticidade"])
  df_pedidos_vazio = pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])

  resultado = processar_panorama(df, df_criticidade_vazio, df_pedidos_vazio, HOJE)

  assert resultado["df"]["COTAÇÃO"].iloc[0] == ""


def test_processar_panorama_pedido_nan_e_none_conta_como_sem_pedido():
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["300001", "300002"],
          "CENTRO DE CUSTO": ["1225", "1225"],
          "DATA EMISSAO": ["01/09/2026", "01/09/2026"],
          "PEDIDO": [float("nan"), None],
          "STATUS": ["", ""],
          "PRODUTO": ["Y1", "Y2"],
      }
  )
  df_criticidade_vazio = pd.DataFrame(columns=["Solicitacao", "Criticidade"])
  df_pedidos_vazio = pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])

  resultado = processar_panorama(df, df_criticidade_vazio, df_pedidos_vazio, HOJE)

  assert (~resultado["df"]["Tem_Pedido"]).all()


def test_processar_panorama_data_emissao_invalida_vira_zero_dias():
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["400001"],
          "CENTRO DE CUSTO": ["1225"],
          "DATA EMISSAO": ["não é uma data"],
          "PEDIDO": [""],
          "STATUS": [""],
          "PRODUTO": ["Z1"],
      }
  )
  df_criticidade_vazio = pd.DataFrame(columns=["Solicitacao", "Criticidade"])
  df_pedidos_vazio = pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])

  resultado = processar_panorama(df, df_criticidade_vazio, df_pedidos_vazio, HOJE)

  assert resultado["df"]["Days"].iloc[0] == 0


def test_processar_panorama_sc_sem_produto_correspondente_na_aba_pedidos():
  """Uma SC com PRODUTO que não existe na aba Pedidos não deve ser marcada
  como Tem_Pedido só porque a SC aparece lá com outro produto."""
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["500001"],
          "CENTRO DE CUSTO": ["1225"],
          "DATA EMISSAO": ["01/09/2026"],
          "PEDIDO": [""],
          "STATUS": [""],
          "PRODUTO": ["OUTRO_PRODUTO"],
      }
  )
  df_criticidade_vazio = pd.DataFrame(columns=["Solicitacao", "Criticidade"])
  df_pedidos = pd.DataFrame({"SOLICITAÇÃO": ["500001"], "PRODUTO": ["PRODUTO_DIFERENTE"]})

  resultado = processar_panorama(df, df_criticidade_vazio, df_pedidos, HOJE)

  assert resultado["df"]["Tem_Pedido"].iloc[0] == False


# --- documentação do comportamento conhecido de dayfirst ----------------------

def test_dayfirst_com_string_dd_mm_aaaa_funciona_corretamente():
  """Formato real que circula pelo Google Sheets neste projeto: string
  "DD/MM/AAAA". Com dayfirst=True o pandas interpreta corretamente."""
  resultado = pd.to_datetime("01/08/2026", dayfirst=True)
  assert resultado == pd.Timestamp("2026-08-01")


def test_dayfirst_com_string_iso_e_ambiguo_comportamento_conhecido_nao_e_bug_aqui():
  """Comportamento conhecido (documentado, não é um bug deste repo pra
  corrigir agora): se a DATA EMISSAO chegasse como string ISO (AAAA-MM-DD)
  em vez do formato real "DD/MM/AAAA", dayfirst=True ainda tenta ler
  dia-antes-de-mês e pode inverter dia/mês quando ambos são <=12. Ver
  observação equivalente no repo irmão (consulta-parente-andrade). Isso
  não afeta a produção aqui porque o dado real chega como "DD/MM/AAAA".
  """
  # "2026-08-01" é 1º de agosto em ISO, mas com dayfirst=True o pandas
  # tenta ler "26-08-01" como ano-mes-dia primeiro na prática moderna do
  # pandas isso é resolvido corretamente pro formato ISO completo (com
  # separador "-" de 4 dígitos de ano), então demonstramos aqui com um
  # Timestamp cru reformatado como str, que é o caso realmente ambíguo.
  valor_como_timestamp = pd.Timestamp("2026-08-01")
  reparseado = pd.to_datetime(str(valor_como_timestamp), dayfirst=True)
  # Comportamento real observado: vira 2026-01-08 (dia e mês trocados) em
  # vez de permanecer 2026-08-01, porque str(Timestamp) produz
  # "2026-08-01 00:00:00" e o parser, com dayfirst=True, prioriza dia
  # antes de mês quando a string tem esse formato ambíguo.
  assert reparseado != valor_como_timestamp


# --- fallback pra CRITICIDADE da própria aba Solicitacoes ---------------------

def test_criticidade_cai_pra_coluna_propria_quando_aba_separada_nao_tem():
  # Caso real, 2026-10-04: SC 141398 e outras 79 tinham criticidade na aba
  # Solicitacoes mas não em Criticidade_Solicitacoes - apareciam em branco.
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["300001", "300002", "300003"],
          "CENTRO DE CUSTO": ["1225", "1225", "1225"],
          "DATA EMISSAO": ["01/09/2026"] * 3,
          "PEDIDO": ["", "", ""],
          "STATUS": ["", "", ""],
          "PRODUTO": ["Y1", "Y2", "Y3"],
          "CRITICIDADE": ["EMERGENCIAL", "NÃO CLASSIFICADO", ""],
      }
  )
  # só a 300003 está na aba separada; a 300001/300002 só têm a coluna própria
  df_crit = pd.DataFrame({"Solicitacao": ["300003"], "Criticidade": ["ROTINEIRA"]})
  df_ped = pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])

  crit = processar_panorama(df, df_crit, df_ped, HOJE)["df"]
  mapa = dict(zip(crit["SOLICITAÇÃO"], crit["CRITICIDADE"]))
  assert mapa["300001"] == "EMERGENCIAL"
  assert mapa["300002"] == "NÃO CLASSIFICADO"
  assert mapa["300003"] == "ROTINEIRA"   # aba separada vale quando tem valor


def test_aba_separada_prevalece_quando_as_duas_tem_valor():
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["300010"],
          "CENTRO DE CUSTO": ["1225"],
          "DATA EMISSAO": ["01/09/2026"],
          "PEDIDO": [""],
          "STATUS": [""],
          "PRODUTO": ["Y9"],
          "CRITICIDADE": ["ROTINEIRA"],
      }
  )
  df_crit = pd.DataFrame({"Solicitacao": ["300010"], "Criticidade": ["EMERGENCIAL"]})
  df_ped = pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])
  crit = processar_panorama(df, df_crit, df_ped, HOJE)["df"]
  assert crit["CRITICIDADE"].iloc[0] == "EMERGENCIAL"


def test_bloqueada_do_totvs_sai_do_backlog():
  from logica_panorama import STATUS_FORA_DO_BACKLOG

  assert "BLOQUEADA" in STATUS_FORA_DO_BACKLOG


def test_atendido_masculino_sai_do_backlog():
  from logica_panorama import STATUS_FORA_DO_BACKLOG

  assert "ATENDIDO" in STATUS_FORA_DO_BACKLOG


# --- compra direta sempre no singular ------------------------------------------

@pytest.mark.parametrize(
    "bruto",
    ["COMPRA DIRETA", "COMPRAS DIRETA", "Compras direta", "compras  direta ", "Compra Direta", "COMPRAS DIRETAS"],
)
def test_normalizar_criticidade_compra_direta_sempre_no_singular(bruto):
  assert normalizar_criticidade(bruto) == "COMPRA DIRETA"


def test_normalizar_criticidade_nao_mexe_nas_outras():
  assert normalizar_criticidade(" rotineira ") == "ROTINEIRA"
  assert normalizar_criticidade("Correção de Processo") == "CORREÇÃO DE PROCESSO"
  assert normalizar_criticidade("") == ""


def test_processar_panorama_trata_compras_direta_como_compra_direta():
  df = pd.DataFrame(
      {
          "SOLICITAÇÃO": ["500001", "500002"],
          "CENTRO DE CUSTO": ["1225", "1225"],
          "DATA EMISSAO": ["01/09/2026", "01/09/2026"],
          "PEDIDO": ["", ""],
          "STATUS": ["", ""],
          "PRODUTO": ["Z1", "Z2"],
          "CRITICIDADE": ["COMPRAS DIRETA", ""],
      }
  )
  # a aba separada vem com o plural, a própria aba com o singular
  df_crit = pd.DataFrame({"Solicitacao": ["500002"], "Criticidade": ["Compras direta"]})
  df_ped = pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])

  resultado = processar_panorama(df, df_crit, df_ped, HOJE)

  assert list(resultado["df"]["CRITICIDADE"]) == ["COMPRA DIRETA", "COMPRA DIRETA"]


def test_centro_de_custo_1217_e_do_ednilson():
  from logica_panorama import MAPA_COMPRADORES

  assert MAPA_COMPRADORES["1217"] == "Ednilson"


def test_centros_de_custo_novos_de_2027():
  from logica_panorama import MAPA_COMPRADORES

  assert MAPA_COMPRADORES["1246"] == "Dayana"
  assert MAPA_COMPRADORES["1247"] == "Sílvio"
  assert MAPA_COMPRADORES["1248"] == "Sílvio"


# --- Comprador pelo "Nome Usuario" do Totvs (coluna NOME USUARIO de Pedidos) -------

def _compradores(usuarios, ccs):
  return list(comprador_por_usuario(pd.Series(usuarios), pd.Series(ccs)))


def test_usuario_ednilson_e_dayana_valem_independente_do_cc():
  # 1225 é CC do Sílvio; 1238 é do Ednilson - o login prevalece nos dois.
  assert _compradores(["EDNILSONBRITO", "DAIANA.LIMA"], ["1225", "1238"]) == ["Ednilson", "Dayana"]


def test_login_e_normalizado_ignora_pontuacao_e_caixa():
  assert _compradores(["daiana.lima", " Ednilson Brito "], ["1225", "1225"]) == ["Dayana", "Ednilson"]


def test_fabioferreira_e_ignorado_e_vale_a_regra_do_cc():
  assert _compradores(["FABIOFERREIRA", "FABIOFERREIRA"], ["1238", "1225"]) == ["Ednilson", "Sílvio"]


def test_silvio_nos_ccs_de_outro_comprador_vale_o_comprador_do_cc():
  # 1238 = Ednilson, 1225 = Sílvio (dele mesmo), 9999 sem dono = Dayana.
  assert _compradores(["SILVIO.SILVEIRA"] * 3, ["1238", "1225", "9999"]) == ["Ednilson", "Sílvio", "Dayana"]


def test_usuario_desconhecido_ou_vazio_cai_no_cc():
  assert _compradores(["APRENDIZ.COMPRAS", "", None], ["1238", "1225", "9999"]) == ["Ednilson", "Sílvio", "Dayana"]


def test_logins_que_nao_sao_de_comprador_ficam_fora_mesmo_em_cc_de_comprador():
  r = _compradores(["LUISROCHA", "JUANMARTINS", "PALOMA.O", "BIANCAGEISSLER"], ["1238", "1225", "1223", "9999"])
  assert r == ["Outros"] * 4


def test_pedidos_de_logins_sem_comprador_nao_entram_no_grafico_mensal():
  tab = _pedidos_tab()
  tab.loc[0:1, "NOME USUARIO"] = "LUISROCHA"   # pedido 1001, CC 1238 (Ednilson)
  r = pedidos_fechados_por_mes(tab)
  assert ("2026-10", "Ednilson") not in set(zip(r["ym"], r["comp"]))
  assert "Outros" not in set(r["comp"])


def test_item_com_pedido_de_login_sem_comprador_nao_conta_pra_ninguem():
  pedidos = pd.DataFrame({"SOLICITAÇÃO": ["100003"], "PRODUTO": ["P3"], "NOME USUARIO": ["JUANMARTINS"]})
  df = processar_panorama(_df_solicitacoes(), _df_criticidade(), pedidos, HOJE)["df"]
  assert dict(zip(df["SOLICITAÇÃO"], df["Comprador_Resp"]))["100003"] == "Outros"


def test_priscila_pelo_login():
  assert _compradores(["priscila.rodrigues", "PRISCILA.OUTRA"], ["1238", "1225"]) == ["Priscila", "Sílvio"]


def test_item_com_pedido_usa_o_usuario_da_aba_pedidos():
  pedidos = pd.DataFrame({
      "SOLICITAÇÃO": ["100003"], "PRODUTO": ["P3"], "NOME USUARIO": ["DAIANA.LIMA"],
  })
  df = processar_panorama(_df_solicitacoes(), _df_criticidade(), pedidos, HOJE)["df"]
  comp = dict(zip(df["SOLICITAÇÃO"], df["Comprador_Resp"]))
  assert comp["100003"] == "Dayana"   # CC 1238 era do Ednilson, o usuário manda
  assert comp["100001"] == "Sílvio"   # sem pedido: segue o CC


def test_sem_coluna_nome_usuario_nada_muda():
  df = processar_panorama(_df_solicitacoes(), _df_criticidade(), _df_pedidos(), HOJE)["df"]
  assert dict(zip(df["SOLICITAÇÃO"], df["Comprador_Resp"]))["100003"] == "Ednilson"


# --- pedidos_fechados_por_mes ---------------------------------------------------------

def _pedidos_tab():
  return pd.DataFrame({
      "PEDIDO": ["1001", "1001", "1002", "1003", "1004", "1005", "1006"],
      "DATA PEDIDO": ["05/10/2026", "05/10/2026", "20/10/2026", "02/11/2026", "03/11/2026", "04/11/2026", ""],
      "CENTRO DE CUSTO": ["1238", "1238", "1225", "1225", "1238", "1238", "1238"],
      "NOME USUARIO": ["EDNILSONBRITO", "EDNILSONBRITO", "SILVIO.SILVEIRA", "DAIANA.LIMA", "FABIOFERREIRA", "EDNILSONBRITO", "EDNILSONBRITO"],
      "STATUS": ["ATENDIDO", "ATENDIDO", "ATENDIDO", "ENVIADO AO FORNECEDOR", "REJEITADO", "EXCLUÍDO DO TOTVS", "ATENDIDO"],
  })


def test_pedidos_por_mes_contam_pedido_uma_vez_e_ignoram_rejeitado_excluido_e_sem_data():
  r = pedidos_fechados_por_mes(_pedidos_tab())
  contagem = {(a, b): int(q) for a, b, q in zip(r["ym"], r["comp"], r["qtd"])}
  assert contagem == {
      ("2026-10", "Ednilson"): 1,   # pedido 1001 (2 linhas) conta 1 vez
      ("2026-10", "Sílvio"): 1,     # Silvio no CC 1225, dele mesmo
      ("2026-11", "Dayana"): 1,     # 1003: usuário DAIANA.LIMA no CC do Sílvio
  }


def test_itens_por_mes_contam_produtos_distintos_do_pedido_no_comprador_dele():
  tab = _pedidos_tab()
  tab["PRODUTO"] = ["A", "B", "A", "A", "A", "A", "A"]  # pedido 1001: 2 itens
  r = pedidos_fechados_por_mes(tab)
  itens = {(a, b): int(i) for a, b, i in zip(r["ym"], r["comp"], r["itens"])}
  assert itens[("2026-10", "Ednilson")] == 2
  assert itens[("2026-10", "Sílvio")] == 1


def test_itens_sem_coluna_produto_contam_linhas():
  r = pedidos_fechados_por_mes(_pedidos_tab())
  assert int(r[(r["ym"] == "2026-10") & (r["comp"] == "Ednilson")]["itens"].iloc[0]) == 2


def test_pedidos_por_mes_sem_coluna_usuario_usa_cc():
  tab = _pedidos_tab().drop(columns=["NOME USUARIO"])
  r = pedidos_fechados_por_mes(tab)
  assert dict(zip(zip(r["ym"], r["comp"]), r["qtd"]))[("2026-11", "Sílvio")] == 1


def test_pedidos_por_mes_vazio_ou_sem_colunas_devolve_vazio():
  assert pedidos_fechados_por_mes(pd.DataFrame(columns=["SOLICITAÇÃO", "PRODUTO"])).empty
  assert list(pedidos_fechados_por_mes(pd.DataFrame()).columns) == ["ym", "comp", "qtd", "itens"]


def test_compra_direta_fica_fora_da_fila_do_comprador_no_snapshot():
  df = _df_solicitacoes()
  crit = pd.DataFrame({"Solicitacao": ["100001", "100005"], "Criticidade": ["COMPRA DIRETA", "ROTINEIRA"]})
  sem = processar_panorama(df, _df_criticidade(), _df_pedidos(), HOJE)["snapshot_atual"]["compradores"]["Sílvio"]["sem_pedido"]
  com = processar_panorama(df, crit, _df_pedidos(), HOJE)["snapshot_atual"]["compradores"]["Sílvio"]["sem_pedido"]
  assert com == sem - 1   # a SC 100001 (compra direta, CC 1225 = Sílvio, em aberto) sai da fila


def test_compra_direta_fica_fora_dos_totais_em_aberto():
  df = _df_solicitacoes()
  crit = pd.DataFrame({"Solicitacao": ["100001", "100005"], "Criticidade": ["COMPRA DIRETA", "ROTINEIRA"]})
  base = processar_panorama(df, _df_criticidade(), _df_pedidos(), HOJE)
  r = processar_panorama(df, crit, _df_pedidos(), HOJE)
  assert "100001" not in set(r["df_aberto"]["SOLICITAÇÃO"])
  assert r["total_sc_unicas_aberto"] == base["total_sc_unicas_aberto"] - 1
  assert r["total_linhas_aberto"] == base["total_linhas_aberto"] - 1
  assert r["sem_pedido_total"] == base["sem_pedido_total"] - 1


# --- Cards e atribuição nova de CCs (vigência 21/12/2026) ----------------------

def test_cards_sao_ednilson_silvio_dayana_e_priscila():
  from logica_panorama import GRUPOS_CARD, mascara_grupo, rotulo_grupo
  df = pd.DataFrame({"Comprador_Resp": ["Dayana", "Priscila", "Sílvio", "Ednilson"]})
  assert [rotulo_grupo(g) for g in GRUPOS_CARD] == ["Ednilson", "Sílvio / Dayana", "Priscila"]
  assert mascara_grupo(df, ("Sílvio", "Dayana")).tolist() == [True, False, True, False]
  assert mascara_grupo(df, ("Priscila",)).tolist() == [False, True, False, False]


def test_comprador_por_cc_regra_antiga_e_vigente():
  from logica_panorama import comprador_por_cc
  ccs = pd.Series(["1225", "1246", "1223", "3006", "1238"])
  assert comprador_por_cc(ccs).tolist() == ["Sílvio", "Dayana", "Dayana", "Dayana", "Ednilson"]
  assert comprador_por_cc(ccs, vigente=True).tolist() == ["Sílvio", "Priscila", "Priscila", "Sílvio", "Ednilson"]


def _sol_vigencia():
  sol = pd.DataFrame({
      "SOLICITAÇÃO": ["400001", "400002", "400003", "400004"],
      "CENTRO DE CUSTO": ["1223", "1223", "3006", "1225"],   # 2 sem dono (era Dayana), 3006, Sílvio
      "DATA EMISSAO": ["01/12/2026"] * 4,
      "PEDIDO": ["", "4500999", "", ""],                     # 400002 já virou pedido
      "STATUS": ["", "", "", ""],
      "PRODUTO": ["P1", "P2", "P3", "P4"],
  })
  crit = pd.DataFrame({"Solicitacao": sol["SOLICITAÇÃO"], "Criticidade": ["ROTINEIRA"] * 4})
  return sol, crit


def test_antes_da_vigencia_tudo_segue_a_regra_antiga():
  sol, crit = _sol_vigencia()
  df = processar_panorama(sol, crit, _df_pedidos(), pd.Timestamp("2026-12-20"))["df"].set_index("SOLICITAÇÃO")
  assert df["Comprador_Resp"].to_dict() == {"400001": "Dayana", "400002": "Dayana", "400003": "Dayana", "400004": "Sílvio"}


def test_a_partir_da_vigencia_so_a_fila_aberta_muda_e_o_historico_fica():
  sol, crit = _sol_vigencia()
  df = processar_panorama(sol, crit, _df_pedidos(), pd.Timestamp("2026-12-21"))["df"].set_index("SOLICITAÇÃO")
  assert df.loc["400001", "Comprador_Resp"] == "Priscila"   # fila aberta dos CCs da Dayana -> Priscila
  assert df.loc["400003", "Comprador_Resp"] == "Sílvio"     # 3006 -> Sílvio / Dayana
  assert df.loc["400004", "Comprador_Resp"] == "Sílvio"
  assert df.loc["400002", "Comprador_Resp"] == "Dayana"     # já atendido: histórico preservado


# --- Prazo conta da APROVAÇÃO; Emergencial em dias úteis (2026-12-18) ----------

def test_dias_emergencial_sao_uteis_e_rotineira_corrida():
  from logica_panorama import dias_desde
  # 2026-12-04 (sexta) -> 2026-12-09 (quarta)
  inicio = pd.Series(pd.to_datetime(["2026-12-04", "2026-12-04"]))
  crit = pd.Series(["EMERGENCIAL", "ROTINEIRA"])
  assert dias_desde(inicio, pd.Timestamp("2026-12-09"), crit).tolist() == [3, 5]


def test_dias_uteis_pulam_fim_de_semana_e_feriado():
  from logica_panorama import dias_desde
  crit = pd.Series(["EMERGENCIAL"])
  # sexta 20/11/2026 é feriado (Consciência Negra): qui 19 -> seg 23 = só o dia 19 e... 
  inicio = pd.Series(pd.to_datetime(["2026-11-19"]))
  assert dias_desde(inicio, pd.Timestamp("2026-11-23"), crit).tolist() == [1]


def test_dias_sem_data_ou_data_futura_viram_zero():
  from logica_panorama import dias_desde
  inicio = pd.Series(pd.to_datetime([None, "2026-12-30"]))
  crit = pd.Series(["ROTINEIRA", "EMERGENCIAL"])
  assert dias_desde(inicio, pd.Timestamp("2026-12-18"), crit).tolist() == [0, 0]


def test_prazo_conta_da_aprovacao_e_cai_na_emissao_quando_nao_ha():
  sol = pd.DataFrame({
      "SOLICITAÇÃO": ["300001", "300002"],
      "CENTRO DE CUSTO": ["1225", "1225"],
      "DATA EMISSAO": ["01/09/2026", "01/09/2026"],
      "DATA APROVACAO": ["10/09/2026", ""],   # a 2ª não tem aprovação
      "PEDIDO": ["", ""],
      "STATUS": ["", ""],
      "PRODUTO": ["P1", "P2"],
  })
  crit = pd.DataFrame({"Solicitacao": ["300001", "300002"], "Criticidade": ["ROTINEIRA", "ROTINEIRA"]})
  df = processar_panorama(sol, crit, _df_pedidos(), HOJE)["df"].set_index("SOLICITAÇÃO")
  assert df.loc["300001", "Days"] == 3    # 10/09 -> 13/09, não 12 dias da emissão
  assert df.loc["300002", "Days"] == 12   # sem aprovação: usa a emissão


# --- filtrar_busca (campo de busca dos popups) ---------------------------------


def _tabela_busca():
  return pd.DataFrame({
      "Solicitação": [143661, 143663, 143668],
      "Cotação": ["022217", None, "022212"],
      "PRODUTO": ["0000000008", "0000003201", "0000003868"],
      "DESCRICAO": ["ÁGUA MINERAL 20 L", "GÁS COMERCIAL GLP", "CARTUCHO TONER MAGENTA"],
      "Dias": [10, 10, 10],
  })


COLUNAS_BUSCA = ["Solicitação", "Cotação", "PRODUTO", "DESCRICAO"]


def test_busca_vazia_devolve_tudo():
  tabela = _tabela_busca()
  assert len(filtrar_busca(tabela, "", COLUNAS_BUSCA)) == 3
  assert len(filtrar_busca(tabela, "   ", COLUNAS_BUSCA)) == 3
  assert len(filtrar_busca(tabela, None, COLUNAS_BUSCA)) == 3


def test_busca_por_solicitacao_cotacao_e_produto_por_trecho():
  tabela = _tabela_busca()
  assert list(filtrar_busca(tabela, "143663", COLUNAS_BUSCA)["Solicitação"]) == [143663]
  assert list(filtrar_busca(tabela, "022212", COLUNAS_BUSCA)["Solicitação"]) == [143668]
  assert list(filtrar_busca(tabela, "3201", COLUNAS_BUSCA)["Solicitação"]) == [143663]


def test_busca_ignora_maiuscula_e_acento():
  tabela = _tabela_busca()
  assert list(filtrar_busca(tabela, "agua", COLUNAS_BUSCA)["Solicitação"]) == [143661]
  assert list(filtrar_busca(tabela, "GAS", COLUNAS_BUSCA)["Solicitação"]) == [143663]


def test_busca_com_varias_palavras_exige_todas():
  tabela = _tabela_busca()
  assert list(filtrar_busca(tabela, "toner magenta", COLUNAS_BUSCA)["Solicitação"]) == [143668]
  assert filtrar_busca(tabela, "toner agua", COLUNAS_BUSCA).empty


def test_busca_nao_olha_colunas_fora_da_lista():
  tabela = _tabela_busca()
  # "Dias" não está nas colunas buscadas: "10" só acharia por acaso nos outros campos.
  assert filtrar_busca(tabela, "10", ["Solicitação", "Cotação"]).empty
