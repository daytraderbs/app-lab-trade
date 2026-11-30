from pathlib import Path
from collections import defaultdict
from math import sqrt

MIN_AMOSTRAS = 20
MAX_VIZINHOS = 50

ESCALAS = (2.0, 5.0, 0.2, 2.0, 2.0, 0.01)


def numero(v):
    try:
        n = float(v)
        return n if n == n and abs(n) != float("inf") else None
    except (TypeError, ValueError):
        return None


def extrair_features(row):
    e9 = numero(row.get("ema_9"))
    e21 = numero(row.get("ema_21"))
    e200 = numero(row.get("ema_200"))
    rsi = numero(row.get("rsi_14"))
    macd = numero(row.get("macd_histogram"))
    atr = numero(row.get("atr_14"))
    preco = numero(row.get("preco"))
    dist = numero(row.get("distancia_ema9_atr"))

    if any(v is None for v in (e9, e21, e200, rsi, macd, atr, preco)):
        return None
    if atr <= 0 or preco <= 0:
        return None

    if dist is None:
        dist = (preco - e9) / atr

    return (
        (e9 - e21) / atr,
        (e21 - e200) / atr,
        rsi / 100,
        macd / atr,
        dist,
        (atr / preco) * 100,
    )


def analyze_history(rows):
    grupos = defaultdict(list)
    finalizados = []

    for r in rows:
        if r.get("status") != "FINALIZADO":
            continue
        if r.get("resultado") not in ("ACERTO", "ERRO", "EMPATE"):
            continue

        retorno = numero(r.get("retorno_pct"))
        if retorno is None:
            continue

        item = {
            "sinal": r.get("sinal", "INDEFINIDO"),
            "regime": r.get("regime") or "NAO_CLASSIFICADO",
            "resultado": r["resultado"],
            "retorno": retorno,
            "features": extrair_features(r),
        }
        finalizados.append(item)
        grupos[(item["regime"], item["sinal"])].append(item)

    acertos = sum(x["resultado"] == "ACERTO" for x in finalizados)
    erros = sum(x["resultado"] == "ERRO" for x in finalizados)

    desempenho = {}
    for (regime, sinal), grupo in grupos.items():
        validos = [x for x in grupo if x["resultado"] != "EMPATE"]
        wins = sum(x["resultado"] == "ACERTO" for x in validos)
        desempenho.setdefault(regime, {})[sinal] = {
            "amostras": len(grupo),
            "acertos": wins,
            "erros": len(validos) - wins,
            "taxa_acerto": round(wins / len(validos) * 100, 2)
            if validos else 0,
            "retorno_medio_pct": round(
                sum(x["retorno"] for x in grupo) / len(grupo), 6
            ),
            "amostra_suficiente": len(grupo) >= MIN_AMOSTRAS,
        }

    return {
        "status": "APRENDIZADO_POR_PADROES",
        "amostras_avaliadas": len(finalizados),
        "amostras_com_features": sum(
            x["features"] is not None for x in finalizados
        ),
        "acertos": acertos,
        "erros": erros,
        "taxa_acerto": round(acertos / (acertos + erros) * 100, 2)
        if acertos + erros else 0,
        "desempenho_por_regime": desempenho,
        "recalibracao_automatica": False,
        "execucao_automatica": False,
    }


def distancia(a, b):
    return sqrt(sum(
        ((x - y) / escala) ** 2
        for x, y, escala in zip(a, b, ESCALAS)
    ) / len(ESCALAS))


def avaliar_padroes(rows, regime, sinal, atuais):
    candidatos = []

    for r in rows:
        if r.get("aprendizado_status") != "FINALIZADO":
            continue
        if r.get("aprendizado_criterio") != "ABERTURA_FECHAMENTO_V2":
            continue

        movimento = r.get("movimento_real")
        if movimento not in ("ALTA", "BAIXA", "NEUTRO"):
            continue

        features = extrair_features(r)
        retorno_bruto = numero(r.get("movimento_retorno_pct"))

        if features is None or retorno_bruto is None:
            continue

        if sinal == "COMPRA":
            resultado = (
                "ACERTO" if movimento == "ALTA"
                else "ERRO" if movimento == "BAIXA"
                else "EMPATE"
            )
            retorno = retorno_bruto
        else:
            resultado = (
                "ACERTO" if movimento == "BAIXA"
                else "ERRO" if movimento == "ALTA"
                else "EMPATE"
            )
            retorno = -retorno_bruto

        mesmo_regime = (r.get("regime") or "NAO_CLASSIFICADO") == regime
        candidatos.append((features, resultado, retorno, mesmo_regime))

    do_regime = [x for x in candidatos if x[3]]
    usar_regime = len(do_regime) >= MIN_AMOSTRAS
    base = do_regime if usar_regime else candidatos

    vizinhos = sorted(
        [(distancia(atuais, x[0]), x) for x in base],
        key=lambda x: x[0]
    )[:MAX_VIZINHOS]

    if len(vizinhos) < MIN_AMOSTRAS:
        return None

    pesos = [1 / (0.2 + d) for d, _ in vizinhos]
    total_peso = sum(pesos)

    wins = sum(
        peso for peso, (_, item) in zip(pesos, vizinhos)
        if item[1] == "ACERTO"
    )
    perdas = sum(
        peso for peso, (_, item) in zip(pesos, vizinhos)
        if item[1] == "ERRO"
    )

    if wins + perdas == 0:
        return None

    retorno_medio = sum(
        peso * item[2]
        for peso, (_, item) in zip(pesos, vizinhos)
    ) / total_peso

    return {
        "amostras_semelhantes": len(vizinhos),
        "probabilidade_estimada_pct": round(
            wins / (wins + perdas) * 100, 2
        ),
        "retorno_medio_pct": round(retorno_medio, 6),
        "regime_correspondente": usar_regime,
        "distancia_media": round(
            sum(peso * d for peso, (d, _) in zip(pesos, vizinhos))
            / total_peso, 4
        ),
    }


def evaluate_decision(
    rows, regime, sinal_base, resumo_adaptativo=None,
    current_features=None
):
    historico = analyze_history(rows)

    resultado = {
        "participacao": True,
        "status": "ATIVA",
        "metodo": "SIMILARIDADE_DE_PADROES",
        "regime": regime,
        "sinal_base": sinal_base,
        "decisao": "AGUARDAR",
        "influencia": "SEM_EVIDENCIA",
        "amostras": 0,
        "probabilidade_estimada_pct": None,
        "probabilidade_compra_pct": None,
        "probabilidade_venda_pct": None,
        "taxa_acerto": None,
        "retorno_medio_pct": None,
        "motivo": "",
        "historico": historico,
        "execucao_automatica": False,
    }

    atuais = extrair_features(current_features or {})
    if atuais is None:
        resultado["motivo"] = "Indicadores atuais incompletos."
        return resultado

    online = prever_modelo_online(
        current_features or {}, (resumo_adaptativo or {}).get("online_model")
    )
    if online is not None:
        prob_alta = online["probabilidade_alta_pct"]
        prob_baixa = online["probabilidade_baixa_pct"]

        resultado.update({
            "metodo": "APRENDIZADO_INCREMENTAL_LOGISTICO",
            "modelo_online": online,
            "amostras": online["amostras"],
            "taxa_acerto": online["acuracia_prequential_pct"],
            "probabilidade_estimada_pct": max(prob_alta, prob_baixa),
            "probabilidade_compra_pct": prob_alta,
            "probabilidade_venda_pct": prob_baixa,
        })

        if prob_alta >= 58:
            resultado["decisao"] = "COMPRA"
            resultado["influencia"] = "APRENDIZADO_ONLINE"
            resultado["motivo"] = (
                f"Modelo incremental: probabilidade de alta "
                f"{prob_alta:.2f}% em {online['amostras']} amostras."
            )
        elif prob_baixa >= 58:
            resultado["decisao"] = "VENDA"
            resultado["influencia"] = "APRENDIZADO_ONLINE"
            resultado["motivo"] = (
                f"Modelo incremental: probabilidade de baixa "
                f"{prob_baixa:.2f}% em {online['amostras']} amostras."
            )
        else:
            resultado["motivo"] = (
                f"Modelo online sem direção suficientemente forte: "
                f"alta {prob_alta:.2f}%, baixa {prob_baixa:.2f}%."
            )

        return resultado

    # A IA adaptativa avalia as duas direções sem depender do sinal-base.
    direcoes = ["COMPRA", "VENDA"]

    avaliadas = []

    for direcao in direcoes:
        padrao = avaliar_padroes(rows, regime, direcao, atuais)
        if padrao is not None:
            avaliadas.append((direcao, padrao))

    resultado["probabilidade_compra_pct"] = next(
        (item["probabilidade_estimada_pct"] for direcao, item in avaliadas
         if direcao == "COMPRA"), None
    )
    resultado["probabilidade_venda_pct"] = next(
        (item["probabilidade_estimada_pct"] for direcao, item in avaliadas
         if direcao == "VENDA"), None
    )

    if not avaliadas:
        resultado["motivo"] = (
            "Histórico semelhante insuficiente para avaliar as direções."
        )
        return resultado

    melhor_direcao, melhor_padrao = max(
        avaliadas,
        key=lambda item: (
            item[1]["probabilidade_estimada_pct"],
            item[1]["retorno_medio_pct"]
        )
    )

    prob = melhor_padrao["probabilidade_estimada_pct"]
    retorno = melhor_padrao["retorno_medio_pct"]

    resultado.update({
        "amostras": melhor_padrao["amostras_semelhantes"],
        "probabilidade_estimada_pct": prob,
        "taxa_acerto": prob,
        "retorno_medio_pct": retorno,
        "distancia_media": melhor_padrao["distancia_media"],
        "regime_correspondente": melhor_padrao["regime_correspondente"],
        "direcao_avaliada": melhor_direcao,
    })

    if prob >= 55 and retorno > 0:
        resultado["decisao"] = melhor_direcao
        resultado["influencia"] = "APOIO_PREDITIVO"
        resultado["motivo"] = (
            "Direção selecionada por padrões históricos semelhantes "
            "com probabilidade mínima e retorno médio positivo."
        )
    elif prob < 45 or retorno < 0:
        resultado["influencia"] = "BLOQUEIO_PREDITIVO"
        resultado["motivo"] = (
            "Padrões semelhantes historicamente desfavoráveis."
        )
    else:
        resultado["motivo"] = "Evidência histórica inconclusiva."

    resultado["execucao_automatica"] = False
    return resultado


def avaliar_duas_direcoes(rows, regime, current_features):
    atuais = extrair_features(current_features or {})
    if atuais is None:
        return {
            "status": "SEM_DADOS",
            "motivo": "Indicadores atuais incompletos.",
            "compra": None,
            "venda": None,
        }

    saida = {}
    for sinal in ("COMPRA", "VENDA"):
        saida[sinal.lower()] = avaliar_padroes(
            rows, regime, sinal, atuais
        )

    return {
        "status": "ATIVA" if any(saida.values()) else "SEM_EVIDENCIA",
        "motivo": "Comparação histórica independente por direção.",
        "compra": saida["compra"],
        "venda": saida["venda"],
    }


# ============================================================
# APRENDIZADO INCREMENTAL PERSISTENTE
# Aprende a direção do candle seguinte usando todos os cenários.
# ============================================================

import json
import sqlite3
from datetime import datetime, timezone

DB_APRENDIZADO = Path(__file__).with_name("adaptive_memory.db")
MIN_AMOSTRAS_ONLINE = 50
TAXA_APRENDIZADO = 0.08


def _conexao_aprendizado():
    con = sqlite3.connect(str(DB_APRENDIZADO), timeout=20)
    con.execute("""
        CREATE TABLE IF NOT EXISTS modelo_online (
            timeframe TEXT PRIMARY KEY,
            pesos TEXT NOT NULL,
            amostras INTEGER NOT NULL DEFAULT 0,
            altas INTEGER NOT NULL DEFAULT 0,
            baixas INTEGER NOT NULL DEFAULT 0,
            acertos_prequential INTEGER NOT NULL DEFAULT 0,
            brier_total REAL NOT NULL DEFAULT 0,
            atualizado_em TEXT
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS eventos_aprendidos (
            evento_id TEXT PRIMARY KEY,
            timeframe TEXT NOT NULL,
            timestamp INTEGER NOT NULL,
            direcao TEXT NOT NULL
        )
    """)
    return con


def _vetor_online(features):
    if features is None:
        return None

    return [
        1.0,
        max(-1.0, min(1.0, features[0] / 5.0)),
        max(-1.0, min(1.0, features[1] / 5.0)),
        max(-1.0, min(1.0, (features[2] - 0.5) * 2.0)),
        max(-1.0, min(1.0, features[3] / 5.0)),
        max(-1.0, min(1.0, features[4] / 5.0)),
        max(0.0, min(1.0, features[5] / 0.05)),
    ]


def _sigmoid(valor):
    valor = max(-30.0, min(30.0, valor))
    return 1.0 / (1.0 + __import__("math").exp(-valor))


def registrar_aprendizado(row, timeframe):
    features = extrair_features(row)
    vetor = _vetor_online(features)

    if vetor is None:
        return False

    direcao = row.get("movimento_real")
    if direcao not in ("ALTA", "BAIXA"):
        return False

    timestamp = int(row["timestamp"])
    chave_modelo = f"{timeframe}:ABERTURA_FECHAMENTO_V2"
    evento_id = f"{chave_modelo}:{timestamp}"
    alvo = 1.0 if direcao == "ALTA" else 0.0

    con = _conexao_aprendizado()
    try:
        with con:
            inserido = con.execute(
                """INSERT OR IGNORE INTO eventos_aprendidos
                   (evento_id, timeframe, timestamp, direcao)
                   VALUES (?, ?, ?, ?)""",
                (evento_id, str(timeframe), timestamp, direcao)
            ).rowcount

            if not inserido:
                return False

            registro = con.execute(
                "SELECT pesos, amostras, altas, baixas, "
                "acertos_prequential, brier_total "
                "FROM modelo_online WHERE timeframe=?",
                (chave_modelo,)
            ).fetchone()

            if registro:
                pesos = json.loads(registro[0])
                n, altas, baixas, acertos, brier = registro[1:]
            else:
                pesos = [0.0] * len(vetor)
                n = altas = baixas = acertos = 0
                brier = 0.0

            prob = _sigmoid(sum(w * x for w, x in zip(pesos, vetor)))
            previsao = 1 if prob >= 0.5 else 0

            if previsao == int(alvo):
                acertos += 1

            brier += (prob - alvo) ** 2

            erro = alvo - prob
            for i in range(len(pesos)):
                regularizacao = 0.001 * pesos[i] if i else 0.0
                pesos[i] += TAXA_APRENDIZADO * (
                    erro * vetor[i] - regularizacao
                )

            n += 1
            altas += int(alvo == 1.0)
            baixas += int(alvo == 0.0)

            con.execute("""
                INSERT OR REPLACE INTO modelo_online
                (timeframe, pesos, amostras, altas, baixas,
                 acertos_prequential, brier_total, atualizado_em)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                chave_modelo, json.dumps(pesos), n, altas, baixas,
                acertos, brier,
                datetime.now(timezone.utc).isoformat()
            ))

        return True
    finally:
        con.close()


def resumo_modelo_online(timeframe):
    con = _conexao_aprendizado()
    try:
        registro = con.execute(
            "SELECT pesos, amostras, altas, baixas, "
            "acertos_prequential, brier_total, atualizado_em "
            "FROM modelo_online WHERE timeframe=?",
            (f"{timeframe}:ABERTURA_FECHAMENTO_V2",)
        ).fetchone()

        if not registro:
            return {
                "status": "EM_APRENDIZADO",
                "metodo": "REGRESSAO_LOGISTICA_INCREMENTAL",
                "amostras": 0,
                "minimo_para_decisao": MIN_AMOSTRAS_ONLINE,
                "execucao_automatica": False
            }

        pesos, n, altas, baixas, acertos, brier, atualizado = registro

        return {
            "status": "ATIVO" if n >= MIN_AMOSTRAS_ONLINE else "EM_APRENDIZADO",
            "metodo": "REGRESSAO_LOGISTICA_INCREMENTAL",
            "pesos": json.loads(pesos),
            "amostras": n,
            "altas": altas,
            "baixas": baixas,
            "acuracia_prequential_pct": round(acertos / n * 100, 2) if n else 0,
            "brier_medio": round(brier / n, 5) if n else None,
            "minimo_para_decisao": MIN_AMOSTRAS_ONLINE,
            "atualizado_em": atualizado,
            "execucao_automatica": False
        }
    finally:
        con.close()


def prever_modelo_online(current_features, modelo):
    if not isinstance(modelo, dict):
        return None

    n = int(modelo.get("amostras", 0))
    pesos = modelo.get("pesos")

    if n < MIN_AMOSTRAS_ONLINE or not isinstance(pesos, list):
        return None

    vetor = _vetor_online(extrair_features(current_features or {}))
    if vetor is None or len(pesos) != len(vetor):
        return None

    prob = _sigmoid(sum(w * x for w, x in zip(pesos, vetor)))

    return {
        "probabilidade_alta_pct": round(prob * 100, 2),
        "probabilidade_baixa_pct": round((1 - prob) * 100, 2),
        "amostras": n,
        "acuracia_prequential_pct": modelo.get("acuracia_prequential_pct"),
        "brier_medio": modelo.get("brier_medio")
    }
