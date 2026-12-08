"""봇 멈춤 메일 알림의 봇 쪽: 주기마다 감시 스크립트(app_script/watchdog.gs 웹 앱)에 '살아 있음' 신호를 보낸다.

신호가 끊기면(봇·NAS가 멈춤) 감시 스크립트가 메일을 보낸다. 프로세스는 살아 있어도 Ollama나 슬랙 연결이 끊긴 경우를
알 수 있도록 두 상태를 함께 보낸다. 신호 전송이 실패해도 봇 동작에는 영향을 주지 않는다.
"""
import logging
import time

import requests

from src import config, llm

log = logging.getLogger("heartbeat")


def payload(slack_ok) -> dict:
    return {"token": config.HEARTBEAT_TOKEN, "ollama": llm.ollama_alive(), "slack": bool(slack_ok()), "model": config.GEN_MODEL}


def beat(slack_ok) -> bool:
    """신호 한 번. 감시 스크립트가 받아들였으면 True. Apps Script 웹 앱은 302로 결과 주소로 넘기므로 따라간다."""
    try:
        r = requests.post(config.HEARTBEAT_URL, json=payload(slack_ok), timeout=config.HTTP_TIMEOUT_SEC)
        ok = r.status_code == 200 and r.json().get("ok") is True
    except Exception as e:      # 네트워크·JSON 오류 모두 봇을 멈추지 않는다(주소·토큰 값은 로그에 남기지 않는다)
        log.warning("감시 신호 전송 실패: %s", type(e).__name__)
        return False
    if not ok:
        log.warning("감시 스크립트가 신호를 거절했습니다(HTTP %s). HEARTBEAT_TOKEN과 웹 앱 배포를 확인하세요.", r.status_code)
    return ok


def loop(slack_ok, interval_sec: int | None = None, first_delay_sec: int = 60) -> None:
    """slack_ok: 슬랙 소켓 연결 여부를 돌려주는 함수. 첫 신호는 슬랙에 연결될 시간을 두고 보낸다."""
    interval = interval_sec or config.HEARTBEAT_INTERVAL_SEC
    log.info("감시 신호 시작(%d초마다)", interval)
    if len(config.HEARTBEAT_TOKEN) < 32:
        log.warning("HEARTBEAT_TOKEN이 32자보다 짧아 감시 스크립트가 받아들이지 않습니다.")
    time.sleep(first_delay_sec)
    while True:
        beat(slack_ok)
        time.sleep(interval)
