import os
import sqlite3
import requests
from datetime import datetime
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright

# ==========================================
# 1. CONFIGURAÇÕES
# ==========================================
FUSO_HORARIO = ZoneInfo("America/Sao_Paulo")
HEADERS_WEB = {"User-Agent": "Mozilla/5.0"}

# Competições do Santos e da Seleção Brasileira
LIGAS_NEYMAR = [
    "bra.1",                 # Brasileirão Série A
    "bra.copa_do_brasil",    # Copa do Brasil
    "bra.camp.paulista",     # Campeonato Paulista
    "conmebol.libertadores", # Libertadores
    "conmebol.sudamericana", # Sul-Americana
    "fifa.worldq.conmebol",  # Eliminatórias
    "fifa.friendly",         # Amistosos Seleção
    "fifa.world",            # Copa do Mundo
]

TIMES_ALVO = ["SANTOS", "BRAZIL", "BRASIL"]


# ==========================================
# 2. CONTROLE DE ESTADO (BANCO DE DADOS)
# ==========================================
def iniciar_banco():
    conn = sqlite3.connect("estado_neymar.db")
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS historico_posts (
            data_jogo TEXT PRIMARY KEY,
            fixture_id TEXT,
            status_postado TEXT
        )
    """)
    conn.commit()
    return conn


def ja_postou_hoje(conn, data_str):
    cursor = conn.cursor()
    cursor.execute("SELECT status_postado FROM historico_posts WHERE data_jogo = ?", (data_str,))
    return cursor.fetchone() is not None


def registrar_post(conn, data_str, fixture_id, status):
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR REPLACE INTO historico_posts (data_jogo, fixture_id, status_postado) VALUES (?, ?, ?)",
        (data_str, str(fixture_id), status)
    )
    conn.commit()


# ==========================================
# 3. FUNÇÃO DE POSTAGEM GRATUITA (PLAYWRIGHT)
# ==========================================
def publicar_post(texto):
    print(f"[{datetime.now(FUSO_HORARIO)}] PUBLICANDO:\n{texto}\n" + "-" * 40)
    auth_token = os.getenv("X_AUTH_TOKEN")
    ct0 = os.getenv("X_CT0")

    if not auth_token or not ct0:
        print("Erro: X_AUTH_TOKEN ou X_CT0 não configurados.")
        return False

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1280, "height": 720},
            )
            context.add_cookies([
                {
                    "name": "auth_token",
                    "value": auth_token,
                    "domain": ".x.com",
                    "path": "/",
                    "secure": True,
                    "httpOnly": True,
                    "sameSite": "None",
                },
                {
                    "name": "ct0",
                    "value": ct0,
                    "domain": ".x.com",
                    "path": "/",
                    "secure": True,
                    "httpOnly": False,
                    "sameSite": "Lax",
                },
            ])

            page = context.new_page()
            page.goto("https://x.com/compose/post", wait_until="domcontentloaded", timeout=30000)

            caixa = page.locator('[data-testid="tweetTextarea_0"]').first
            caixa.wait_for(state="visible", timeout=25000)
            caixa.click()
            page.keyboard.type(texto, delay=25)
            page.wait_for_timeout(1000)

            botao_postar = page.locator('[data-testid="tweetButton"]').first
            botao_postar.wait_for(state="visible", timeout=10000)
            botao_postar.click()
            page.wait_for_timeout(4000)

            browser.close()
        return True
    except Exception as e:
        print(f"Erro ao postar no X: {e}")
        return False


# ==========================================
# 4. CONSULTAS DE FUTEBOL (GRATUITO / SEM CHAVE)
# ==========================================
def buscar_jogo_do_dia(data_espn):
    """Verifica se Santos ou Seleção Brasileira jogam na data (YYYYMMDD)."""
    for liga in LIGAS_NEYMAR:
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{liga}/scoreboard?dates={data_espn}"
        try:
            resp = requests.get(url, headers=HEADERS_WEB, timeout=15).json()
        except Exception:
            continue

        for evento in resp.get("events", []):
            nome_evento = evento.get("name", "").upper()
            if any(time in nome_evento for time in TIMES_ALVO):
                estado_espn = evento.get("status", {}).get("type", {}).get("state", "pre")
                # Mapeia para os mesmos status do seu código original:
                # pre -> NS | in -> LIVE | post -> FT
                mapa_status = {"pre": "NS", "in": "LIVE", "post": "FT"}
                return {
                    "fixture_id": evento["id"],
                    "liga": liga,
                    "status": mapa_status.get(estado_espn, "NS"),
                }
    return None


def verificar_relacionado_e_gols(liga, fixture_id):
    """Checa se Neymar está na escalação (titular/banco) e busca os minutos dos gols."""
    url_summary = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{liga}/summary?event={fixture_id}"
    try:
        resp = requests.get(url_summary, headers=HEADERS_WEB, timeout=15).json()
    except Exception:
        return None, []

    rosters = resp.get("rosters", [])
    # Se a súmula ainda não foi carregada pela fonte, retorna None para aguardar
    if not rosters:
        return None, []

    relacionado = False
    for time in rosters:
        for item in time.get("roster", []):
            nome_jogador = item.get("athlete", {}).get("displayName", "").lower()
            if "neymar" in nome_jogador:
                relacionado = True
                break

    minutos_gols = []
    for evento in resp.get("keyEvents", []):
        if not evento.get("scoringPlay"):
            continue
        # Ignora disputa de pênaltis após prorrogação (período 5)
        if evento.get("period", {}).get("number", 1) > 4:
            continue

        for participante in evento.get("participants", []):
            nome_autor = participante.get("athlete", {}).get("displayName", "").lower()
            if "neymar" in nome_autor:
                minuto = evento.get("clock", {}).get("displayValue", "")
                if minuto:
                    minutos_gols.append(minuto)

    return relacionado, minutos_gols


# ==========================================
# 5. LÓGICA PRINCIPAL (ORQUESTRADOR)
# ==========================================
def executar_rotina():
    conn = iniciar_banco()
    agora = datetime.now(FUSO_HORARIO)
    hoje_str = agora.strftime("%Y-%m-%d")
    hoje_espn = agora.strftime("%Y%m%d")
    hoje_br = agora.strftime("%d/%m/%Y")

    # Regra 0: Se já cumpriu a missão de hoje, encerra imediatamente.
    if ja_postou_hoje(conn, hoje_str):
        print("Postagem de hoje já realizada. Encerrando.")
        return

    jogo = buscar_jogo_do_dia(hoje_espn)

    # CENÁRIO A: Não há nenhum jogo dos times do Neymar hoje
    if not jogo:
        if agora.hour >= 10:
            mensagem = f"HOJE NÃO TEM GOL DO NEYMAR 😢\n📅 {hoje_br}"
            if publicar_post(mensagem):
                registrar_post(conn, hoje_str, "0", "SEM_JOGO")
        else:
            print("Sem jogo hoje. Aguardando dar 10h para postar.")
        return

    # CENÁRIO B: Há jogo hoje!
    fixture_id = jogo["fixture_id"]
    liga = jogo["liga"]
    status_jogo = jogo["status"]

    # Se o jogo ainda não começou (NS), apenas aguarda.
    if status_jogo == "NS":
        print("Jogo ainda não começou. Aguardando...")
        return

    relacionado, minutos_gols = verificar_relacionado_e_gols(liga, fixture_id)

    # Súmula ainda não publicada pela fonte durante o início do jogo
    if relacionado is None:
        print("Aguardando publicação da escalação oficial...")
        return

    # Sub-cenário B1: O time joga hoje, mas Neymar NÃO foi relacionado
    if not relacionado and status_jogo in ["LIVE", "FT"]:
        mensagem = f"HOJE NÃO TEM GOL DO NEYMAR 😢\n📅 {hoje_br}"
        if publicar_post(mensagem):
            registrar_post(conn, hoje_str, fixture_id, "NAO_RELACIONADO")
        return

    # Sub-cenário B2: Neymar FOI relacionado, mas o jogo ainda está rolando
    if relacionado and status_jogo != "FT":
        print("Neymar relacionado e jogo em andamento. Aguardando apito final...")
        return

    # Sub-cenário B3: Neymar FOI relacionado e o jogo ACABOU (FT)
    if relacionado and status_jogo == "FT":
        qtd_gols = len(minutos_gols)

        if qtd_gols == 0:
            mensagem = f"HOJE NÃO TEVE GOL DO NEYMAR 😢\n📅 {hoje_br}"
        elif qtd_gols == 1:
            mensagem = f"HOJE TEVE GOL DO NEYMAR 😃\n⚽ Gol aos {minutos_gols[0]}\n📅 {hoje_br}"
        else:
            lista_minutos = ", ".join(minutos_gols)
            mensagem = f"HOJE TEVE GOLS DO NEYMAR 😃\n⚽ Gols aos {lista_minutos}\n📅 {hoje_br}"

        if publicar_post(mensagem):
            registrar_post(conn, hoje_str, fixture_id, f"JOGO_FINALIZADO_{qtd_gols}_GOLS")


if __name__ == "__main__":
    executar_rotina()