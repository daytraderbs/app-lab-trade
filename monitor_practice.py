import os
import time
import csv
import json
import threading
import requests
from pathlib import Path
from datetime import datetime, timezone

from iqoptionapi.stable_api import IQ_Option
from iqoptionapi import stable_api
from iqoptionapi.ws.chanels.changebalance import Changebalance
from indicators import calculate_indicators
from strategy import generate_signal
from market_regime import classify_market
from adaptive_engine import analyze_history, registrar_aprendizado, resumo_modelo_online

IQ_USER = os.environ["IQ_USER"]
IQ_PASS = os.environ["IQ_PASS"]

ATIVO = "EURUSD"
TIMEFRAME = 60
CANDLES_COUNT = 205

ARQUIVO = Path("monitor_practice.csv")
RENDER_URL = "https://app-lab-trade-1.onrender.com/api/v1/monitor/update"
COMMAND_URL = "https://app-lab-trade-1.onrender.com/api/v1/monitor/commands"
COMMAND_RESULT_URL = "https://app-lab-trade-1.onrender.com/api/v1/monitor/command-result"
TOKEN_SEGURANCA = os.environ.get("TOKEN_SEGURANCA")


# Observação independente dos eventos de mudança de conta da IQ Option.
evento_mudanca_conta = threading.Event()
estado_mudanca_conta = {}
lock_mudanca_conta = threading.Lock()


def observar_evento_conta(ws, mensagem, opcode, fin):
    if not fin:
        return

    try:
        dados = json.loads(mensagem)

        if dados.get("name") != "balance-changed":
            return

        saldo = dados.get("msg", {}).get("current_balance", {})

        with lock_mudanca_conta:
            estado_mudanca_conta.clear()
            estado_mudanca_conta.update({
                "id": saldo.get("id"),
                "type": saldo.get("type"),
                "amount": saldo.get("amount"),
                "received_at": time.monotonic()
            })
            evento_mudanca_conta.set()

    except Exception as erro:
        print(f"Aviso no observador de conta: {erro}")


COLUNAS = [
    "timestamp",
    "data_hora",
    "sinal",
    "score",
    "preco",
    "ema_9",
    "ema_21",
    "ema_200",
    "rsi_14",
    "macd_histogram",
    "atr_14",
    "distancia_ema9_atr",
    "regime",
    "status",
    "resultado",
    "retorno_pct",
    "aprendizado_status",
    "movimento_real",
    "movimento_retorno_pct",
    "aprendizado_criterio",
    "adaptive_sinal",
    "adaptive_status",
    "adaptive_resultado",
    "adaptive_retorno_pct"
]


def conectar():
    print("Conectando à IQ Option...")
    api = IQ_Option(IQ_USER, IQ_PASS)

    try:
        status, mensagem = api.connect()

        if not status:
            raise ConnectionError(str(mensagem))

        cliente_ws = api.api.websocket_client
        cliente_ws.wss.on_data = observar_evento_conta

        print("Conexão estabelecida. Observador de conta instalado.")
        return api

    except Exception:
        try:
            conexao = getattr(api, "api", None)
            if conexao is not None:
                conexao.close()
                print("Conexão encerrada por segurança.")
        except Exception as erro:
            print(f"Aviso ao encerrar conexão: {erro}")

        raise



def reconectar(api):
    print("Reconectando à IQ Option...")
    status, mensagem = api.connect()

    if not status:
        raise ConnectionError(str(mensagem))

    cliente_ws = api.api.websocket_client
    cliente_ws.wss.on_data = observar_evento_conta

    print("Reconexão estabelecida. Observador de conta reinstalado.")
    return api


def carregar_historico():
    if not ARQUIVO.exists():
        with ARQUIVO.open("w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=COLUNAS).writeheader()
        return []

    with ARQUIVO.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def salvar_historico(rows):
    temporario = ARQUIVO.with_name(ARQUIVO.name + ".tmp")

    try:
        with temporario.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=COLUNAS)
            writer.writeheader()
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())

        os.replace(temporario, ARQUIVO)

    except Exception:
        if temporario.exists():
            temporario.unlink()
        raise


def formatar_candle(c):
    return {
        "timestamp": datetime.fromtimestamp(
            float(c["from"]), timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "open": float(c["open"]),
        "high": float(c["max"]),
        "low": float(c["min"]),
        "close": float(c["close"]),
        "volume": int(c["volume"])
    }


def analisar_candle(historico, indice):
    dados = [
        formatar_candle(c)
        for c in historico[:indice + 1]
    ]

    indicadores = calculate_indicators(dados)

    if "error" in indicadores:
        return None

    decisao = generate_signal(indicadores)

    if "error" in decisao:
        return None

    return indicadores, decisao


def obter_regime(historico, indice):
    try:
        dados = [
            formatar_candle(c)
            for c in historico[:indice + 1]
        ]
        classificacao = classify_market(dados)

        if isinstance(classificacao, dict):
            return classificacao.get("regime", "INDEFINIDO")

    except Exception as erro:
        print(f"Aviso na classificação do regime: {erro}")

    return "INDEFINIDO"


def atualizar_resultados(rows, candles):
    mapa = {int(c["from"]): c for c in candles}
    alterado = False

    # Mantém intacta a avaliação histórica dos sinais COMPRA/VENDA.
    for row in rows:
        if row.get("status") != "PENDENTE":
            continue

        candle = mapa.get(int(row["timestamp"]) + TIMEFRAME)
        if candle is None:
            continue

        abertura = float(candle["open"])
        fechamento = float(candle["close"])
        if abertura <= 0:
            continue

        retorno = (fechamento - abertura) / abertura * 100
        sinal = row.get("sinal")

        if sinal == "COMPRA":
            resultado = "ACERTO" if retorno > 0 else "ERRO" if retorno < 0 else "EMPATE"
        else:
            retorno = -retorno
            resultado = "ACERTO" if retorno > 0 else "ERRO" if retorno < 0 else "EMPATE"

        row["status"] = "FINALIZADO"
        row["resultado"] = resultado
        row["retorno_pct"] = round(retorno, 6)
        alterado = True

        print(f"Resultado {sinal}: {resultado} | Retorno: {retorno:.6f}%")

    # Avaliação independente dos vereditos adaptativos.
    for row in rows:
        if row.get("adaptive_status") != "PENDENTE":
            continue

        candle = mapa.get(int(row["timestamp"]) + TIMEFRAME)
        if candle is None:
            continue

        abertura = float(candle["open"])
        fechamento = float(candle["close"])
        if abertura <= 0:
            continue

        retorno = (fechamento - abertura) / abertura * 100
        sinal = row.get("adaptive_sinal")

        if sinal == "COMPRA":
            resultado = "ACERTO" if retorno > 0 else "ERRO" if retorno < 0 else "EMPATE"
        elif sinal == "VENDA":
            retorno = -retorno
            resultado = "ACERTO" if retorno > 0 else "ERRO" if retorno < 0 else "EMPATE"
        elif sinal == "AGUARDAR":
            row["adaptive_status"] = "FINALIZADO"
            row["adaptive_resultado"] = "AGUARDAR"
            row["adaptive_retorno_pct"] = 0
            alterado = True
            print("Resultado ADAPTATIVO: AGUARDAR | sem operação.")
            continue
        else:
            continue

        row["adaptive_status"] = "FINALIZADO"
        row["adaptive_resultado"] = resultado
        row["adaptive_retorno_pct"] = round(retorno, 6)
        alterado = True

        print(f"Resultado ADAPTATIVO {sinal}: {resultado} | Retorno: {retorno:.6f}%")

    # Aprendizado direcional: inclui COMPRA, VENDA e AGUARDAR.
    for row in rows:
        if row.get("aprendizado_status") != "PENDENTE":
            continue

        candle = mapa.get(int(row["timestamp"]) + TIMEFRAME)
        if candle is None:
            continue

        abertura_seguinte = float(candle["open"])
        fechamento_seguinte = float(candle["close"])

        if abertura_seguinte <= 0:
            continue

        retorno_movimento = (
            (fechamento_seguinte - abertura_seguinte)
            / abertura_seguinte * 100
        )

        if retorno_movimento > 0:
            movimento = "ALTA"
        elif retorno_movimento < 0:
            movimento = "BAIXA"
        else:
            movimento = "NEUTRO"

        row["movimento_real"] = movimento
        row["movimento_retorno_pct"] = round(retorno_movimento, 6)
        row["aprendizado_criterio"] = "ABERTURA_FECHAMENTO_V2"
        row["aprendizado_status"] = "FINALIZADO"
        alterado = True

        if movimento in ("ALTA", "BAIXA"):
            try:
                atualizado = registrar_aprendizado(
                    row, "1m" if TIMEFRAME == 60 else "15m"
                )
                if atualizado:
                    print(
                        f"Aprendizado atualizado: {movimento} | "
                        f"candle {row['timestamp']}"
                    )
            except Exception as erro:
                print(f"Falha no aprendizado incremental: {erro}")

    return alterado


def mostrar_estatisticas(rows):
    avaliados = [
        r for r in rows
        if r["status"] == "FINALIZADO"
    ]

    acertos = sum(r["resultado"] == "ACERTO" for r in avaliados)
    erros = sum(r["resultado"] == "ERRO" for r in avaliados)
    empates = sum(r["resultado"] == "EMPATE" for r in avaliados)

    total = acertos + erros

    taxa = (acertos / total * 100) if total else 0

    print("\n===== ESTATÍSTICAS DO MONITOR =====")
    print(f"Operações avaliadas: {len(avaliados)}")
    print(f"Acertos: {acertos}")
    print(f"Erros: {erros}")
    print(f"Empates: {empates}")
    print(f"Taxa de acerto: {taxa:.2f}%")
    print("Execução de ordens: DESATIVADA")
    print("==================================\n")



def consultar_comandos():
    if not TOKEN_SEGURANCA:
        return None
    try:
        resposta = requests.get(
            COMMAND_URL,
            headers={"X-Trader-Token": TOKEN_SEGURANCA},
            timeout=5
        )
        resposta.raise_for_status()
        dados = resposta.json()

        tf = dados.get("timeframe")
        return {
            "timeframe": tf if tf in ("1m", "15m") else None,
            "account_command": dados.get("account_command"),
            "manual_order": dados.get("manual_order"),
            "real_authorized": dados.get("real_authorized", False),
            "account_status": dados.get("account_status", {})
        }
    except requests.RequestException as erro:
        print(f"Falha ao consultar comandos: {erro}")
        return None



def validar_autorizacao_ordem(comandos, ordem):
    if not ordem:
        return False

    estado = comandos.get("account_status") or {}

    return (
        comandos.get("real_authorized") is True
        and estado.get("status") == "CONFIRMADO"
        and estado.get("confirmed") == "REAL"
        and ordem.get("account") == "REAL"
    )


def comando_ainda_pendente(command_id):
    dados = consultar_comandos()
    if not dados:
        return False

    comando = dados.get("account_command")
    return (
        isinstance(comando, dict)
        and comando.get("command_id") == command_id
        and comando.get("account") == "REAL"
    )


def enviar_resultado_comando(command_id, sucesso, account_id=None, account_type=None, mensagem="", balance=None):
    payload = {
        "command_id": command_id,
        "account": "REAL",
        "success": sucesso,
        "account_id": account_id,
        "account_type": account_type,
        "balance": balance,
        "message": mensagem
    }

    resposta = requests.post(
        COMMAND_RESULT_URL,
        json=payload,
        headers={"X-Trader-Token": TOKEN_SEGURANCA},
        timeout=10
    )
    resposta.raise_for_status()
    return resposta.json()


def enviar_resultado_ordem(command_id, sucesso, mensagem="", order_id=""):
    payload = {
        "command_id": command_id,
        "success": sucesso,
        "order_id": str(order_id or ""),
        "message": mensagem
    }

    url = COMMAND_RESULT_URL.rsplit("/", 1)[0] + "/manual-order-result"

    resposta = requests.post(
        url,
        json=payload,
        headers={"X-Trader-Token": TOKEN_SEGURANCA},
        timeout=10
    )
    resposta.raise_for_status()
    return resposta.json()


def executar_ordem_manual(api, ordem):
    if not isinstance(ordem, dict):
        raise ValueError("Ordem inválida.")

    lado = ordem.get("side")
    tipo = ordem.get("option_type")
    ativo = ordem.get("active") or ATIVO

    valor = float(ordem.get("amount", 0))
    duracao = ordem.get("duration")

    if lado not in ("COMPRA", "VENDA"):
        raise ValueError("Direção inválida.")

    if tipo not in ("binary", "digital"):
        raise ValueError("Tipo de operação inválido.")

    if not valor > 0 or not valor < float("inf"):
        raise ValueError("Valor da operação inválido.")

    if isinstance(duracao, bool) or not isinstance(duracao, int):
        raise ValueError("Duração inválida.")

    if not 1 <= duracao <= 60:
        raise ValueError("Duração fora do limite permitido.")

    if not api.check_connect():
        raise RuntimeError("IQ Option desconectada. Ordem não enviada.")

    direcao = "call" if lado == "COMPRA" else "put"

    if tipo == "binary":
        resultado = api.buy(valor, ativo, direcao, duracao)
    else:
        resultado = api.buy_digital_spot(
            ativo, valor, direcao, duracao
        )

    if isinstance(resultado, tuple):
        if len(resultado) >= 2 and isinstance(resultado[0], bool):
            sucesso, identificador = resultado[0], resultado[1]
        elif len(resultado) >= 2:
            identificador, sucesso = resultado[0], resultado[1]
        else:
            sucesso, identificador = bool(resultado[0]), ""
    else:
        sucesso = bool(resultado)
        identificador = ""

    if not sucesso:
        raise RuntimeError("IQ Option não confirmou a abertura da operação.")

    return str(identificador or "")


def processar_comando_conta(api, comando):
    if not isinstance(comando, dict):
        return

    command_id = comando.get("command_id")

    if not command_id or comando.get("account") != "REAL":
        return

    if not comando_ainda_pendente(command_id):
        print("Comando REAL cancelado ou expirado. Nenhuma alteração feita.")
        return

    try:
        # Aguarda o perfil sem permitir espera infinita.
        limite = time.monotonic() + 10
        perfil = None

        while time.monotonic() < limite:
            perfil = getattr(api.api.profile, "msg", None)
            if isinstance(perfil, dict) and perfil.get("balances"):
                break
            time.sleep(0.2)

        if not isinstance(perfil, dict):
            raise RuntimeError("Perfil da IQ Option não recebido.")

        saldos = perfil.get("balances", [])

        conta_real = next(
            (
                conta for conta in saldos
                if conta.get("type") == 1
                and conta.get("id") is not None
            ),
            None
        )

        if conta_real is None:
            raise RuntimeError("Conta REAL não encontrada na IQ Option.")

        real_id = conta_real["id"]

        if not comando_ainda_pendente(command_id):
            print("Solicitação cancelada antes da troca REAL.")
            return

        # Limpa eventos anteriores para exigir uma confirmação nova.
        with lock_mudanca_conta:
            estado_mudanca_conta.clear()
            evento_mudanca_conta.clear()
            solicitacao_em = time.monotonic()

        # Solicita a troca pelo canal WebSocket autenticado da IQ Option.
        Changebalance(api.api)(real_id)

        # Exige evento novo de confirmação da própria IQ Option.
        if not evento_mudanca_conta.wait(timeout=12):
            raise RuntimeError(
                "A IQ Option não confirmou a troca de conta no prazo esperado."
            )

        with lock_mudanca_conta:
            evento = dict(estado_mudanca_conta)

        if evento.get("received_at", 0) < solicitacao_em:
            raise RuntimeError("Evento de confirmação anterior à solicitação.")

        if str(evento.get("id")) != str(real_id):
            raise RuntimeError("O ID recebido não corresponde à conta REAL.")

        if evento.get("type") != 1:
            raise RuntimeError("A IQ Option não confirmou o tipo REAL (1).")

        # Atualiza as inscrições locais após confirmação do servidor,
        # mesmo se o comando tiver sido cancelado durante a solicitação.
        id_anterior = stable_api.global_value.balance_id

        if id_anterior is not None and str(id_anterior) != str(real_id):
            api.position_change_all("unsubscribeMessage", id_anterior)

        api.position_change_all("subscribeMessage", real_id)
        stable_api.global_value.balance_id = real_id

        if not comando_ainda_pendente(command_id):
            print("Comando cancelado após a confirmação. REAL permanece bloqueado.")
            return

        enviar_resultado_comando(
            command_id,
            True,
            real_id,
            1,
            "IQ Option confirmou a conta REAL por evento balance-changed.",
            float(evento["amount"])
        )

        print("Conta REAL confirmada pela IQ Option. Ordens continuam bloqueadas.")

    except Exception as erro:
        print(f"Falha na confirmação da conta REAL: {erro}")

        if comando_ainda_pendente(command_id):
            try:
                enviar_resultado_comando(
                    command_id,
                    False,
                    None,
                    None,
                    str(erro)
                )
            except requests.RequestException as envio_erro:
                print(f"Falha ao comunicar o resultado: {envio_erro}")


def enviar_estado_render(rows, candles):
    if not TOKEN_SEGURANCA:
        return

    finalizados = [
        r for r in rows if r["status"] == "FINALIZADO"
    ]

    acertos = sum(r["resultado"] == "ACERTO" for r in finalizados)
    erros = sum(r["resultado"] == "ERRO" for r in finalizados)
    empates = sum(r["resultado"] == "EMPATE" for r in finalizados)

    total = acertos + erros

    adaptativos_finalizados = [
        r for r in rows
        if r.get("adaptive_status") == "FINALIZADO"
        and r.get("adaptive_sinal") in ("COMPRA", "VENDA")
    ]
    adaptativa_aguardares = sum(
        r.get("adaptive_status") == "FINALIZADO"
        and r.get("adaptive_sinal") == "AGUARDAR"
        for r in rows
    )
    adaptive_acertos = sum(
        r.get("adaptive_resultado") == "ACERTO"
        for r in adaptativos_finalizados
    )
    adaptive_erros = sum(
        r.get("adaptive_resultado") == "ERRO"
        for r in adaptativos_finalizados
    )
    adaptive_empates = sum(
        r.get("adaptive_resultado") == "EMPATE"
        for r in adaptativos_finalizados
    )
    adaptive_total = adaptive_acertos + adaptive_erros

    resumo = analyze_history(rows)
    resumo["online_model"] = resumo_modelo_online(
        "1m" if TIMEFRAME == 60 else "15m"
    )

    payload = {
        "latest": rows[-1] if rows else {},
        "history": rows[-300:],
        "adaptive": resumo,
        "candles": [formatar_candle(c) for c in candles[-205:]],
        "stats": {
            "avaliadas": len(finalizados),
            "acertos": acertos,
            "erros": erros,
            "empates": empates,
            "pendentes": sum(r["status"] == "PENDENTE" for r in rows),
            "taxa_acerto": round(acertos / total * 100, 2) if total else 0,
            "taxa_acerto_adaptativa": (
                round(adaptive_acertos / adaptive_total * 100, 2)
                if adaptive_total else None
            ),
            "adaptativa_avaliadas": len(adaptativos_finalizados),
            "adaptativa_aguardares": adaptativa_aguardares,
            "adaptativa_acertos": adaptive_acertos,
            "adaptativa_erros": adaptive_erros,
            "adaptativa_empates": adaptive_empates
        },
        "pair": ATIVO,
        "timeframe": "1m" if TIMEFRAME == 60 else "15m",
        "source": "monitor_practice"
    }

    try:
        resposta = requests.post(
            RENDER_URL,
            json=payload,
            headers={"X-Trader-Token": TOKEN_SEGURANCA},
            timeout=15
        )
        resposta.raise_for_status()
        print("Painel Render: dados sincronizados.")

        base_url = RENDER_URL.rsplit("/api/", 1)[0]
        resposta_ia = requests.get(
            f"{base_url}/api/v1/hybrid-analysis",
            headers={"X-Trader-Token": TOKEN_SEGURANCA},
            timeout=15
        )
        resposta_ia.raise_for_status()
        resultado_ia = resposta_ia.json()

        adaptativo = resultado_ia.get("adaptive_analysis") or {}
        print("\\n=== VEREDITO ÚNICO DA IA ===")
        print("DECISÃO:", resultado_ia.get("decision", "AGUARDAR"))
        print("MÉTODO:", adaptativo.get("metodo", adaptativo.get("method", "--")))
        print("AMOSTRAS:", adaptativo.get("amostras", adaptativo.get("samples", "--")))
        print("CHANCE COMPRA:", adaptativo.get("probabilidade_compra_pct", "--"), "%")
        print("CHANCE VENDA:", adaptativo.get("probabilidade_venda_pct", "--"), "%")

        decisao_adaptativa = adaptativo.get("decisao", "AGUARDAR")
        if decisao_adaptativa in ("COMPRA", "VENDA", "AGUARDAR") and rows:
            timestamp_atual = int(rows[-1]["timestamp"])
            row_atual = next(
                (
                    r for r in reversed(rows)
                    if int(r.get("timestamp", 0)) == timestamp_atual
                ),
                None
            )

            if row_atual is not None and not row_atual.get("adaptive_sinal"):
                row_atual["adaptive_sinal"] = decisao_adaptativa
                row_atual["adaptive_status"] = "PENDENTE"
                row_atual["adaptive_resultado"] = ""
                row_atual["adaptive_retorno_pct"] = ""
                salvar_historico(rows)
                print("Veredito adaptativo registrado:", decisao_adaptativa)

        motivos = resultado_ia.get("decision_reasons", [])
        if isinstance(motivos, list):
            for motivo in motivos[:3]:
                print("-", motivo)

    except requests.RequestException as erro:
        print(f"Falha ao sincronizar com Render: {erro}")



def executar():
    global TIMEFRAME, ARQUIVO
    api = conectar()
    rows = carregar_historico()
    registrados = {int(r["timestamp"]) for r in rows}

    primeiro_ciclo = not rows
    ultimo_timestamp = max(registrados, default=0)
    falhas_candles = 0
    retomada_pendente = bool(rows)

    print("Monitor de mercado iniciado — sem seleção de conta.")
    print("Ordens reais e operações automáticas: DESATIVADAS.")

    while True:
        try:
            comandos = consultar_comandos()

            if comandos:
                processar_comando_conta(
                    api,
                    comandos.get("account_command")
                )

            ordem_manual = comandos.get("manual_order") if comandos else None
            if ordem_manual:
                command_id = ordem_manual.get("command_id")
                mensagem = (
                    "Ordem recusada: AI Trade Lab opera exclusivamente "
                    "em modo de análise. Nenhuma ordem foi enviada."
                )
                print(mensagem)
                if command_id:
                    try:
                        enviar_resultado_ordem(command_id, False, mensagem)
                    except Exception as erro:
                        print(f"Falha ao comunicar recusa da ordem: {erro}")

            solicitado = comandos.get("timeframe") if comandos else None
            if solicitado:
                novo = 60 if solicitado == "1m" else 900
                if novo != TIMEFRAME:
                    TIMEFRAME = novo
                    ARQUIVO = Path("monitor_practice.csv" if novo == 60 else "monitor_practice_15m.csv")
                    rows = carregar_historico()
                    registrados = {int(r["timestamp"]) for r in rows}
                    primeiro_ciclo = not rows
                    ultimo_timestamp = max(registrados, default=0)
                    retomada_pendente = True
                    print(f"Timeframe alterado para {solicitado}: {ARQUIVO}")
            if not api.check_connect():
                print("Conexão perdida. STAND-BY. Reconectando...")
                retomada_pendente = True
                api = reconectar(api)
                falhas_candles = 0
                time.sleep(2)
                continue

            agora = time.time()
            candles = api.get_candles(
                ATIVO, TIMEFRAME, CANDLES_COUNT, agora
            )

            if candles is None:
                retomada_pendente = True
                falhas_candles += 1
                print(f"Falha ao receber candles: {falhas_candles}/2")

                if not api.check_connect() or falhas_candles >= 2:
                    print("Falhas consecutivas. STAND-BY. Reconectando...")
                    retomada_pendente = True
                    api = reconectar(api)
                    falhas_candles = 0
                    time.sleep(2)
                else:
                    time.sleep(5)
                continue

            falhas_candles = 0

            try:
                ultimo_fechamento = max(
                    float(c["to"]) for c in candles
                )
            except (TypeError, KeyError, ValueError):
                print("Candles inválidos. STAND-BY.")
                retomada_pendente = True
                time.sleep(5)
                continue

            if ultimo_fechamento < time.time() - 15:
                print("Dados atrasados. STAND-BY até sincronizar.")
                retomada_pendente = True
                time.sleep(5)
                continue

            fechados = sorted(
                [
                    c for c in (candles or [])
                    if float(c["to"]) <= time.time() - 1
                ],
                key=lambda c: float(c["from"])
            )

            if len(fechados) < 200:
                retomada_pendente = True
                print("STAND-BY: aguardando histórico suficiente...")
                time.sleep(10)
                continue

            alterado = False

            if retomada_pendente:
                for row in rows:
                    if row.get("status") == "PENDENTE":
                        row["status"] = "EXPIRADO"
                        row["resultado"] = "EXPIRADO"
                        row["retorno_pct"] = ""
                        alterado = True

                ultimo_timestamp = max(
                    int(c["from"]) for c in fechados
                )

                for row in list(rows):
                    if (
                        int(row.get("timestamp", 0)) == ultimo_timestamp
                        and row.get("status") != "FINALIZADO"
                    ):
                        rows.remove(row)
                        registrados.discard(ultimo_timestamp)
                        alterado = True

                primeiro_ciclo = False
                retomada_pendente = False
                indices = [len(fechados) - 1]
                print(
                    "Retomada sincronizada com a IQ Option. "
                    "Analisando a última vela fechada e as 10 anteriores."
                )
            else:
                alterado = atualizar_resultados(rows, fechados)

                if primeiro_ciclo:
                    indices = [len(fechados) - 1]
                    primeiro_ciclo = False
                else:
                    indices = [
                        i for i, c in enumerate(fechados)
                        if int(c["from"]) not in registrados
                        and int(c["from"]) > ultimo_timestamp
                    ]

            for i in indices:
                candle = fechados[i]
                timestamp = int(candle["from"])

                if timestamp in registrados or i < 199:
                    continue

                analise = analisar_candle(fechados, i)

                if analise is None:
                    continue

                indicadores, decisao = analise
                sinal = decisao["signal"]

                row = {
                    "timestamp": timestamp,
                    "data_hora": datetime.fromtimestamp(
                        timestamp, timezone.utc
                    ).isoformat(),
                    "sinal": sinal,
                    "score": decisao["score"],
                    "preco": indicadores["last_close"],
                    "ema_9": indicadores["ema_9"],
                    "ema_21": indicadores["ema_21"],
                    "ema_200": indicadores["ema_200"],
                    "rsi_14": indicadores["rsi_14"],
                    "macd_histogram": indicadores["macd_histogram"],
                    "atr_14": indicadores["atr_14"],
                    "distancia_ema9_atr": decisao[
                        "distance_from_ema9_atr"
                    ],
                    "regime": obter_regime(fechados, i),
                    "status": (
                        "PENDENTE" if sinal in ("COMPRA", "VENDA")
                        else "SEM_OPERACAO"
                    ),
                    "resultado": "",
                    "retorno_pct": "",
                    "aprendizado_status": "PENDENTE",
                    "movimento_real": "",
                    "movimento_retorno_pct": "",
                    "aprendizado_criterio": ""
                }

                rows.append(row)
                registrados.add(timestamp)
                ultimo_timestamp = timestamp

                print(
                    f"\nNovo sinal: {sinal} | "
                    f"Preço: {row['preco']} | "
                    f"Score: {row['score']}"
                )

                for motivo in decisao["reasons"]:
                    print("-", motivo)

                alterado = True

            if alterado:
                salvar_historico(rows)

            em_formacao = sorted(
                [c for c in (candles or [])
                 if float(c["to"]) > time.time() - 1],
                key=lambda c: float(c["from"])
            )
            candles_painel = fechados[-204:] + em_formacao[-1:]
            enviar_estado_render(rows, candles_painel)
            mostrar_estatisticas(rows)
            time.sleep(10)

        except KeyboardInterrupt:
            salvar_historico(rows)
            print("\nMonitor encerrado pelo usuário.")
            break

        except Exception as erro:
            retomada_pendente = True
            print(f"Erro no monitor. STAND-BY: {erro}")
            time.sleep(5)


if __name__ == "__main__":
    executar()
