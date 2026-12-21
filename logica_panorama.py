"""Logica pura de transformacao/calculo do Panorama de Requisicoes Pendentes,
extraida de app.py para poder ser testada sem depender do runtime do
Streamlit (session_state, st.cache_data, etc).

Cobre: normalizacao de Centro de Custo e Comprador responsavel, join de
Criticidade (aba separada, alimentada manualmente enquanto o TOTVS nao
carrega esse campo), calculo de idade (Days) e classificacao de
aging/SLA, marcacao de Tem_Pedido (propria linha OU aba Pedidos) e
separacao do backlog "em aberto", alem do snapshot diario usado no
comparativo historico.

Nenhuma funcao aqui chama st.* nem faz I/O de rede/planilha - so recebe
DataFrames/valores ja carregados (por quem os obteve, streamlit ou teste)
e devolve DataFrames/valores calculados. A logica foi movida de app.py
sem alteracoes de comportamento.
"""
import unicodedata

import numpy as np
import pandas as pd

COL_SC = "SOLICITAÇÃO"
COL_CC = "CENTRO DE CUSTO"
COL_DT_EMISSAO = "DATA EMISSAO"
COL_DT_APROVACAO = "DATA APROVACAO"
COL_PEDIDO_NUM = "PEDIDO"
COL_CRITICIDADE = "CRITICIDADE"
COL_COTACAO = "COTAÇÃO"

MAPA_COMPRADORES = {
    "1225": "Sílvio",
    "1235": "Sílvio",
    "1244": "Sílvio",
    "1241": "Sílvio",
    "1245": "Sílvio",
    "1238": "Ednilson",
    "1243": "Ednilson",
    "1239": "Ednilson",
    "1232": "Ednilson",
    "1217": "Ednilson",
    "1246": "Dayana",
    "1247": "Sílvio",
    "1248": "Sílvio",
}

# Status manuais lançados no Portal do Comprador (nunca mexidos por aqui,
# só lidos) - uma Solicitação nesses estados não entra no backlog "em
# aberto" deste painel. REVISAR é escrito pelo script
# atualizar_pendencias_abertas.py quando a Solicitação não aparece mais no
# browse "Pendências SC" do TOTVS nem tem Pedido - sinal de que fechou por
# algum caminho que a gente ainda não sabe qual, e o comprador precisa
# checar (rejeitou? virou contrato? etc).
#
# ATENDIDA/REJEITADA/PEDIDO GERADO são gravados pelo import de Solicitações
# do Portal Gestão de Compras (repo consulta-parente-andrade), a partir da
# coluna Legenda do próprio relatório do Totvs - também fecham a Solicitação
# mesmo sem a célula PEDIDO desta linha estar preenchida (visto ao vivo,
# 2026-09-30: SC 140492/140496, Totvs confirma "totalmente atendida" mas o
# Num. Pedido não veio de volta em algumas linhas do relatório de SC, então
# Tem_Pedido sozinho não bastava e o item ficava "Fora do Prazo" pra sempre).
STATUS_FORA_DO_BACKLOG = {
    "REJEITADO", "CONTRATO", "REVISAR",
    "ATENDIDA", "REJEITADA", "PEDIDO GERADO",
    # Legenda "Solicitacao bloqueada" do Totvs: a SC nao esta mais aguardando
    # cotacao/compra (caso real, 2026-10-13: SC 141552 ainda no backlog).
    "BLOQUEADA",
    # Grade nova de status das Solicitacoes (2026-10-27): Legenda "Totalmente
    # Atendida" agora grava ATENDIDO (masculino).
    "ATENDIDO",
}

# Limite de SLA (dias) por criticidade - mesmo usado nos cartões "SLA Médio".
# Serve de base pra classificar a idade de um item ainda sem Pedido em
# No Prazo/Atenção/Fora do Prazo (ver classificar_aging).
LIMITE_SLA_DIAS = {"EMERGENCIAL": 3, "ROTINEIRA": 15}
LIMITE_SLA_PADRAO = 15

# O prazo conta a partir da DATA DE APROVAÇÃO da solicitação (regra do usuário,
# 2026-12-18; antes contava da emissão). Rotineira: 15 dias corridos;
# Emergencial: 3 dias ÚTEIS (seg-sex, sem feriados). Sem data de aprovação na
# linha, cai na data de emissão.
CRITICIDADES_DIAS_UTEIS = {"EMERGENCIAL"}

# Feriados que não contam como dia útil (nacionais + Manaus/Amazonas).
# Precisa de manutenção anual: acrescentar o ano seguinte em dezembro.
FERIADOS = [
    # 2026
    "2026-01-01", "2026-02-16", "2026-02-17", "2026-04-03", "2026-04-21",
    "2026-05-01", "2026-06-04", "2026-09-05", "2026-09-07", "2026-10-12",
    "2026-10-24", "2026-11-02", "2026-11-20", "2026-12-25",
    # 2027
    "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-26", "2027-04-21",
    "2027-05-01", "2027-05-27", "2027-09-05", "2027-09-07", "2027-10-12",
    "2027-10-24", "2027-11-02", "2027-11-20", "2027-12-25",
]


def dias_desde(inicio, hoje, criticidade):
  """Idade em dias (int) de cada linha: corridos, ou úteis nas criticidades de
  CRITICIDADES_DIAS_UTEIS. `inicio` = Série de datas (NaT vira 0 dia)."""
  hoje_d = np.datetime64(pd.Timestamp(hoje).date(), "D")
  inicio_ok = inicio.notna()
  ini = inicio.fillna(pd.Timestamp(hoje)).values.astype("datetime64[D]")
  corridos = (hoje_d - ini).astype(int)
  uteis = np.busday_count(ini, hoje_d, holidays=FERIADOS)
  eh_util = criticidade.astype(str).str.strip().str.upper().isin(CRITICIDADES_DIAS_UTEIS).values
  dias = np.where(eh_util, uteis, corridos)
  dias = np.where(inicio_ok.values, dias, 0)
  return pd.Series(np.clip(dias, 0, None), index=inicio.index).astype(int)

COMPRADORES = ["Ednilson", "Dayana", "Sílvio", "Priscila"]
COMPRADORES_SNAPSHOT = COMPRADORES
COMPRADOR_PADRAO = "Dayana"

# Nova atribuição por centro de custo, a partir de 21/12/2026 (regra do usuário):
# a Dayana deixa os CCs que atendia e passa a dividir com o Sílvio os CCs dele
# (o card vira "Sílvio / Dayana"); os CCs que eram dela (todos os sem dono
# definido + o 1246) ficam com a Priscila; o CC 3006 é do Sílvio/Dayana.
# O histórico NÃO muda: só a fila em aberto (itens ainda sem Pedido) usa a
# regra nova; itens já atendidos mantêm o comprador da regra antiga.
VIGENCIA_NOVA_ATRIBUICAO = pd.Timestamp("2026-12-21")
MAPA_COMPRADORES_VIGENTE = {**MAPA_COMPRADORES, "1246": "Priscila", "3006": "Sílvio"}
COMPRADOR_PADRAO_VIGENTE = "Priscila"

# Cards do bloco DESEMPENHO INDIVIDUAL: Sílvio e Dayana dividem os mesmos
# centros de custo (desde 2026-12-21), então aparecem num card só,
# "Sílvio / Dayana" - a fila (itens sem Pedido) é a dos CCs atribuídos e os
# pedidos contam para quem emitiu (Comprador_Resp). Os demais seguem 1 por card.
GRUPOS_CARD = [("Ednilson",), ("Sílvio", "Dayana"), ("Priscila",)]


def rotulo_grupo(membros):
  return " / ".join(membros)


def mascara_grupo(df, membros):
  """Linhas atribuídas a qualquer comprador do grupo (Comprador_Resp)."""
  return df["Comprador_Resp"].isin(list(membros))


def _sem_acento(texto):
  decomposto = unicodedata.normalize("NFKD", str(texto))
  return "".join(c for c in decomposto if not unicodedata.combining(c)).casefold()


def filtrar_busca(tabela, termo, colunas):
  """Linhas de `tabela` em que TODAS as palavras de `termo` aparecem em alguma
  das `colunas` (sem diferenciar maiúscula/acento; busca por trecho, então
  "3201" acha o produto 0000003201). Termo vazio devolve a tabela inteira."""
  palavras = _sem_acento(termo or "").split()
  colunas = [c for c in colunas if c in tabela.columns]
  if not palavras or not colunas:
    return tabela
  texto_linha = (
      tabela[colunas]
      .fillna("")
      .astype(str)
      .apply(lambda col: col.map(_sem_acento))
      .agg(" | ".join, axis=1)
  )
  mascara = pd.Series(True, index=tabela.index)
  for palavra in palavras:
    mascara &= texto_linha.str.contains(palavra, regex=False)
  return tabela[mascara]


# Coluna da aba Pedidos com o "Nome Usuario" do MATA121 (gravada pelo import).
COL_USUARIO_PEDIDO = "NOME USUARIO"

# Login do Totvs (so letras/numeros, maiusculo) -> comprador. Só quem está
# aqui define o comprador pelo usuário; qualquer outro login cai na regra do
# centro de custo (MAPA_COMPRADORES):
#   - FABIOFERREIRA: ignorado de propósito (regra do usuário, 2026-12-04);
#   - SILVIO.SILVEIRA: fica de fora porque vale a regra do CC - nos CCs dele
#     é dele, nos CCs de outro comprador o pedido é do comprador daquele CC.
USUARIO_COMPRADOR = {
    "EDNILSONBRITO": "Ednilson",
    "DAIANALIMA": "Dayana",
    "PRISCILARODRIGUES": "Priscila",
}

# Logins que NÃO são de nenhum comprador atual (regra do usuário, 2026-12-04):
# pedidos deles não entram na conta de ninguém - nem pelo centro de custo. Os
# itens com pedido emitido por eles ficam com o rótulo SEM_COMPRADOR, que não
# é um comprador do painel.
SEM_COMPRADOR = "Outros"
USUARIOS_SEM_COMPRADOR = {"LUISROCHA", "JUANMARTINS", "PALOMAO", "BIANCAGEISSLER"}  # PALOMAO = PALOMA.O

# Pedidos que não contam como "pedido fechado" no gráfico mensal: o Totvs
# deixou de ter o pedido, ou ele foi rejeitado.
STATUS_PEDIDO_NAO_FECHADO = {"EXCLUÍDO DO TOTVS", "EXCLUIDO DO TOTVS", "REJEITADO"}


def _usuario_normalizado(valor):
  return "".join(c for c in str(valor).upper() if c.isalnum()) if pd.notna(valor) else ""


def comprador_por_cc(ccs, vigente=False):
  """Série de CC (texto, sem '.0') -> comprador pela regra do centro de custo.
  vigente=True usa a atribuição nova (a partir de VIGENCIA_NOVA_ATRIBUICAO)."""
  if vigente:
    return ccs.map(MAPA_COMPRADORES_VIGENTE).fillna(COMPRADOR_PADRAO_VIGENTE)
  return ccs.map(MAPA_COMPRADORES).fillna(COMPRADOR_PADRAO)


def comprador_por_usuario(usuarios, ccs):
  """Comprador de cada pedido a partir do 'Nome Usuario' do Totvs; sem login
  reconhecido (ou vazio, ou FABIOFERREIRA, ou SILVIO.SILVEIRA) vale o centro
  de custo; os de USUARIOS_SEM_COMPRADOR viram SEM_COMPRADOR. Duas séries com o mesmo índice."""
  por_cc = comprador_por_cc(ccs)
  normalizado = usuarios.map(_usuario_normalizado)
  direto = normalizado.map(USUARIO_COMPRADOR)
  direto = direto.where(~normalizado.isin(USUARIOS_SEM_COMPRADOR), SEM_COMPRADOR)
  return direto.fillna(por_cc)


def _chave_numerica(serie):
  return serie.astype(str).str.split(".").str[0].str.strip()


def pedidos_fechados_por_mes(df_pedidos):
  """Pedidos distintos emitidos por mês (DATA PEDIDO) e comprador:
  DataFrame ym ('AAAA-MM'), comp, qtd (pedidos) e itens (linhas distintas
  PEDIDO+PRODUTO desses pedidos). Cada pedido conta uma vez, no comprador
  da sua primeira linha, e leva todos os seus itens junto. Sem a coluna NOME USUARIO na aba (ainda
  não importada) a atribuição cai toda na regra do centro de custo."""
  colunas = ["ym", "comp", "qtd", "itens"]
  precisa = {"PEDIDO", "DATA PEDIDO", "CENTRO DE CUSTO"}
  if df_pedidos is None or df_pedidos.empty or not precisa.issubset(df_pedidos.columns):
    return pd.DataFrame(columns=colunas)
  p = df_pedidos.copy()
  p["_ped"] = _chave_numerica(p["PEDIDO"])
  p = p[p["_ped"].str.match(r"^\d+$")]
  if "STATUS" in p.columns:
    status = p["STATUS"].fillna("").astype(str).str.strip().str.upper()
    p = p[~status.isin(STATUS_PEDIDO_NAO_FECHADO)]
  p["_dt"] = pd.to_datetime(p["DATA PEDIDO"], errors="coerce", dayfirst=True)
  p = p.dropna(subset=["_dt"])
  if p.empty:
    return pd.DataFrame(columns=colunas)
  p["_cc"] = _chave_numerica(p["CENTRO DE CUSTO"])
  usuarios = p[COL_USUARIO_PEDIDO] if COL_USUARIO_PEDIDO in p.columns else pd.Series("", index=p.index)
  p["_comp"] = comprador_por_usuario(usuarios, p["_cc"])
  if "PRODUTO" in p.columns:
    p["_item"] = _chave_numerica(p["PRODUTO"])
    itens_por_pedido = p.drop_duplicates(["_ped", "_item"]).groupby("_ped").size()
  else:
    itens_por_pedido = p.groupby("_ped").size()
  p = p[p["_comp"] != SEM_COMPRADOR]
  if p.empty:
    return pd.DataFrame(columns=colunas)
  unicos = p.drop_duplicates("_ped")
  unicos = unicos.assign(ym=unicos["_dt"].dt.strftime("%Y-%m"), itens=unicos["_ped"].map(itens_por_pedido))
  return (
      unicos.groupby(["ym", "_comp"]).agg(qtd=("_ped", "size"), itens=("itens", "sum")).reset_index()
      .rename(columns={"_comp": "comp"})[colunas]
      .sort_values(["ym", "comp"]).reset_index(drop=True)
  )


# A criticidade de compra direta vem escrita de jeitos diferentes conforme a
# origem ("Compras direta", "COMPRAS DIRETA", "Compra Direta"...). O sistema
# trata tudo como a mesma coisa: "COMPRA DIRETA" (singular).
CRITICIDADE_COMPRA_DIRETA = "COMPRA DIRETA"
_VARIANTES_COMPRA_DIRETA = {"COMPRAS DIRETA", "COMPRAS DIRETAS", "COMPRA DIRETAS"}


def normalizar_criticidade(valor):
  """Caixa alta, sem espaços sobrando e com compra direta sempre no singular."""
  texto = " ".join(str(valor).split()).upper()
  return CRITICIDADE_COMPRA_DIRETA if texto in _VARIANTES_COMPRA_DIRETA else texto

# O fechamento mensal vai do dia 26 do mês anterior ao dia 25 do mês (ex.:
# "set/26" = 26/08 a 25/09) - a emissão do dia 26 em diante já cai no mês
# seguinte.
DIA_CORTE_FECHAMENTO = 25


def periodo_fechamento(datas, dia_corte=DIA_CORTE_FECHAMENTO):
  """Série de datas -> Série de Period('M') do mês de fechamento de cada uma."""
  datas = pd.to_datetime(datas)
  periodo = datas.dt.to_period("M")
  return periodo.where(datas.dt.day <= dia_corte, periodo + 1)


def classificar_aging(row, col_criticidade=COL_CRITICIDADE):
  limite = LIMITE_SLA_DIAS.get(
      str(row[col_criticidade]).strip().upper(), LIMITE_SLA_PADRAO
  )
  dias = row["Days"]
  if dias > limite:
    return "Fora do Prazo"
  elif dias >= limite * 0.7:
    return "Atenção"
  else:
    return "No Prazo"


def processar_panorama(df, df_criticidade, df_pedidos, hoje):
  """Recebe os 3 DataFrames crus (Solicitacoes, Criticidade, Pedidos) e a
  data base (pd.Timestamp), devolve um dict com tudo que app.py precisa
  pra renderizar: o df enriquecido, o recorte "em aberto", os totais e o
  snapshot do dia (pra comparativo histórico)."""
  df = df.copy()
  df.columns = df.columns.astype(str).str.strip()

  col_sc = COL_SC
  col_cc = COL_CC
  col_dt_emissao = COL_DT_EMISSAO
  col_pedido_num = COL_PEDIDO_NUM
  col_criticidade = COL_CRITICIDADE
  col_cotacao = COL_COTACAO

  df[col_dt_emissao] = pd.to_datetime(
      df[col_dt_emissao], errors="coerce", dayfirst=True
  )
  if COL_DT_APROVACAO in df.columns:
    df[COL_DT_APROVACAO] = pd.to_datetime(
        df[COL_DT_APROVACAO], errors="coerce", dayfirst=True
    )
    df["Data_Inicio_SLA"] = df[COL_DT_APROVACAO].fillna(df[col_dt_emissao])
  else:
    df["Data_Inicio_SLA"] = df[col_dt_emissao]

  df["CC_clean"] = (
      pd.to_numeric(df[col_cc], errors="coerce")
      .fillna(df[col_cc])
      .astype(str)
      .str.split(".")
      .str[0]
      .str.strip()
  )
  # Qualquer Centro de Custo que não esteja explicitamente mapeado pra
  # Sílvio ou Ednilson acima é da Dayana.
  df["Comprador_Resp"] = comprador_por_cc(df["CC_clean"])

  # Criticidade vem de uma aba separada ("Criticidade_Solicitacoes"),
  # alimentada manualmente enquanto o TOTVS não carrega esse campo (troca
  # de sistema em andamento - ver atualizar_criticidade.py). Faz join pelo
  # número da Solicitação; o que ainda não tem correspondência fica "" -
  # some naturalmente dos gauges de Rotineira/Emergencial até o próximo
  # arquivo de Cotações preencher.
  chave_solic = df[col_sc].astype(str).str.split(".").str[0].str.strip()
  mapa_criticidade = (
      df_criticidade.dropna(subset=["Solicitacao"])
      .set_index("Solicitacao")["Criticidade"]
      .to_dict()
  )
  da_aba = chave_solic.map(mapa_criticidade)
  # Fallback: a própria aba Solicitacoes também tem uma coluna CRITICIDADE,
  # atualizada pelo Portal Gestão de Compras a cada export de Cotações
  # (atualizar_criticidade_solicitacoes.py) - a aba separada acima não
  # recebe esse upsert. Caso real (2026-10-04): 80 Solicitações (ex.: SC
  # 141398) tinham criticidade na própria aba mas não na separada, e
  # apareciam em branco no painel. Quando as duas têm valor, a da aba
  # separada continua valendo (hoje as duas concordam 100%).
  if col_criticidade in df.columns:
    propria = (
        df[col_criticidade].astype(str).str.strip()
        .replace({"nan": "", "None": "", "NaN": ""})
    )
  else:
    propria = pd.Series("", index=df.index)
  sem_valor_na_aba = da_aba.isna() | (da_aba.astype(str).str.strip() == "")
  # Normaliza caixa/espaços: as duas fontes misturam "Rotineira" (export do
  # TOTVS) e "ROTINEIRA" (digitado), e o gráfico Criticidade x Status
  # agrupa por texto exato - virava 4 grupos em vez de 2.
  df[col_criticidade] = (
      da_aba.where(~sem_valor_na_aba, propria).fillna("").map(normalizar_criticidade)
  )

  # Número da Cotação já vem pronto na própria aba Solicitacoes (coluna
  # COTAÇÃO) - nem toda Solicitação teve cotação aberta, então fica ""
  # quando não há. Sem join nenhum, é só normalizar (mesma defesa contra
  # ".0" de coluna numérica usada em CC_clean acima) e completar com zero
  # à esquerda - o código de Cotação é sempre 6 dígitos, mas quando a
  # célula vira número real no Excel/Sheets (em vez de texto) o zero à
  # esquerda se perde (ex: "021227" vira "21227").
  if col_cotacao in df.columns:
    cotacao = (
        df[col_cotacao].fillna("").astype(str).str.split(".").str[0].str.strip()
    )
    eh_numerica = cotacao.str.match(r"^\d+$") & (cotacao != "")
    df[col_cotacao] = cotacao.where(~eh_numerica, cotacao.str.zfill(6))
  else:
    df[col_cotacao] = ""

  df["Days"] = dias_desde(df["Data_Inicio_SLA"], hoje, df[col_criticidade])

  # Pedido Gerado = Atendida, sempre - seja porque a própria célula
  # PEDIDO da Solicitação já tem número, seja porque já existe uma linha
  # correspondente na aba Pedidos (a "baixa" oficial). Os dois sinais se
  # complementam: a célula pode estar preenchida antes da aba Pedidos
  # notar, ou vice-versa.
  s_ped = df[col_pedido_num].dropna().astype(str).str.strip()
  pedido_na_propria_linha = (
      s_ped.str.contains(r"\d", regex=True)
      & (s_ped != "")
      & (s_ped.str.upper() != "NAN")
  ).reindex(df.index, fill_value=False)

  chave_prod = df["PRODUTO"].astype(str).str.split(".").str[0].str.strip()
  chave_solic_produto = chave_solic + "|" + chave_prod
  if not df_pedidos.empty and "SOLICITAÇÃO" in df_pedidos.columns and "PRODUTO" in df_pedidos.columns:
    chaves_pedidos = set(
        df_pedidos["SOLICITAÇÃO"].astype(str).str.split(".").str[0].str.strip()
        + "|"
        + df_pedidos["PRODUTO"].astype(str).str.split(".").str[0].str.strip()
    )
  else:
    chaves_pedidos = set()
  pedido_na_aba_pedidos = chave_solic_produto.isin(chaves_pedidos)

  df["Tem_Pedido"] = pedido_na_propria_linha | pedido_na_aba_pedidos

  # Item que já virou Pedido tem comprador pelo "Nome Usuario" do Totvs
  # (coluna NOME USUARIO da aba Pedidos); o que ainda não tem Pedido segue
  # a regra do centro de custo, não há usuário a olhar.
  if (
      not df_pedidos.empty
      and COL_USUARIO_PEDIDO in df_pedidos.columns
      and "SOLICITAÇÃO" in df_pedidos.columns
      and "PRODUTO" in df_pedidos.columns
  ):
    ped = df_pedidos.copy()
    ped["_chave"] = _chave_numerica(ped["SOLICITAÇÃO"]) + "|" + _chave_numerica(ped["PRODUTO"])
    ped["_usuario"] = ped[COL_USUARIO_PEDIDO].fillna("").astype(str).str.strip()
    usuario_por_chave = (
        ped[ped["_usuario"] != ""].drop_duplicates("_chave").set_index("_chave")["_usuario"]
    )
    usuario_do_item = chave_solic_produto.map(usuario_por_chave)
    com_usuario = usuario_do_item.notna()
    if com_usuario.any():
      df.loc[com_usuario, "Comprador_Resp"] = comprador_por_usuario(
          usuario_do_item[com_usuario], df.loc[com_usuario, "CC_clean"]
      )

  # Fora do backlog "em aberto": tem Pedido gerado, OU está num dos
  # status manuais/de revisão que tiram a Solicitação da fila (ver
  # STATUS_FORA_DO_BACKLOG). O resto é o que realmente ainda aguarda
  # compra, e aí sim entra na classificação de idade.
  status_fechado = (
      df["STATUS"].astype(str).str.strip().str.upper().isin(STATUS_FORA_DO_BACKLOG)
  )
  df["Status_Detalhado"] = pd.Series("Atendidas", index=df.index).where(
      df["Tem_Pedido"] | status_fechado, None
  )
  mask_sem_pedido = df["Status_Detalhado"].isna()
  df.loc[mask_sem_pedido, "Status_Detalhado"] = df.loc[mask_sem_pedido].apply(
      classificar_aging, axis=1
  )

  # Atribuição nova de CCs (a partir de 21/12/2026): só a fila em aberto muda
  # de comprador; o que já foi atendido mantém o comprador antigo (histórico).
  if pd.Timestamp(hoje) >= VIGENCIA_NOVA_ATRIBUICAO:
    em_aberto = df["Status_Detalhado"] != "Atendidas"
    df.loc[em_aberto, "Comprador_Resp"] = comprador_por_cc(
        df.loc[em_aberto, "CC_clean"], vigente=True
    )

  # Compra direta não é backlog de compra (não passa por cotação/fila): fica
  # fora de todos os totais "em aberto" - volumetria, gauges, TOP 10 CC,
  # criticidade x status, itens críticos (decisão do usuário, 2026-12-14).
  df_aberto = df[
      (df["Status_Detalhado"] != "Atendidas")
      & (df[col_criticidade].astype(str).str.upper() != CRITICIDADE_COMPRA_DIRETA)
  ].copy()
  df_aberto = df_aberto.dropna(subset=[col_sc])
  df_aberto[col_sc] = (
      df_aberto[col_sc].astype(str).str.split(".").str[0].str.zfill(6)
  )

  total_linhas_aberto = int(len(df_aberto))
  unique_scs_aberto = df_aberto.drop_duplicates(subset=[col_sc]).copy()
  total_sc_unicas_aberto = int(len(unique_scs_aberto))

  # --- CORREÇÃO: Contagem de itens sem pedido restrita aos itens EM ABERTO ---
  sem_pedido_total = int(
      (~df_aberto["Tem_Pedido"].fillna(False).astype(bool)).sum()
  )

  # SLA médio só faz sentido pra itens ainda em aberto - "Days" mede idade
  # desde a Solicitação, e uma vez com Pedido isso deixa de ser uma
  # espera de compra (o acompanhamento daí em diante é no Portal Gestão
  # de Compras, não aqui).
  df_geral_crit = df[df["Status_Detalhado"] != "Atendidas"].copy()

  if col_criticidade:
    df_geral_crit = df_geral_crit[
        df_geral_crit[col_criticidade]
        .astype(str)
        .str.upper()
        .isin(["ROTINEIRA", "EMERGENCIAL"])
    ]

  mean_rot = (
      df_geral_crit[
          df_geral_crit[col_criticidade].astype(str).str.upper() == "ROTINEIRA"
      ]["Days"].mean()
      if col_criticidade and not df_geral_crit.empty
      else float("nan")
  )
  mean_emg = (
      df_geral_crit[
          df_geral_crit[col_criticidade].astype(str).str.upper() == "EMERGENCIAL"
      ]["Days"].mean()
      if col_criticidade and not df_geral_crit.empty
      else float("nan")
  )

  sla_geral_rot = int(round(mean_rot, 0)) if not pd.isna(mean_rot) else 0
  sla_geral_emg = int(round(mean_emg, 0)) if not pd.isna(mean_emg) else 0

  snapshot_atual = {
      "total_scs_aberto": total_sc_unicas_aberto,
      "total_linhas_aberto": total_linhas_aberto,
      "sem_pedido_total": sem_pedido_total,
      "compradores": {},
  }

  for comp in COMPRADORES_SNAPSHOT:
    df_c = df[df["Comprador_Resp"] == comp]
    # Mesma regra do painel: compra direta não entra na fila do comprador.
    df_c_aberto = df_c[
        (df_c["Status_Detalhado"] != "Atendidas")
        & (df_c[col_criticidade].astype(str).str.upper() != CRITICIDADE_COMPRA_DIRETA)
    ]

    sem_ped_comp = int(
        (~df_c_aberto["Tem_Pedido"].fillna(False).astype(bool)).sum()
    )
    pedidos_emitidos_comp = int(
        df_c["Tem_Pedido"].fillna(False).astype(bool).sum()
    )
    snapshot_atual["compradores"][comp] = {
        "total": int(len(df_c)),
        "sem_pedido": sem_ped_comp,
        "comprados": pedidos_emitidos_comp,
    }

  return {
      "df": df,
      "df_aberto": df_aberto,
      "unique_scs_aberto": unique_scs_aberto,
      "total_linhas_aberto": total_linhas_aberto,
      "total_sc_unicas_aberto": total_sc_unicas_aberto,
      "sem_pedido_total": sem_pedido_total,
      "sla_geral_rot": sla_geral_rot,
      "sla_geral_emg": sla_geral_emg,
      "snapshot_atual": snapshot_atual,
      "pedidos_mensais": pedidos_fechados_por_mes(df_pedidos),
  }
