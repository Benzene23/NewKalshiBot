"""Optional free push notifications: ntfy.sh topic and/or Discord webhook."""
import requests


def notify(cfg, title: str, body: str) -> None:
    try:
        if cfg.ntfy_topic:
            requests.post(f"https://ntfy.sh/{cfg.ntfy_topic}", data=body.encode(),
                          headers={"Title": title}, timeout=10)
        if cfg.discord_webhook:
            requests.post(cfg.discord_webhook, json={"content": f"**{title}**\n{body}"[:1900]}, timeout=10)
    except requests.RequestException as e:
        print(f"  ! notification failed: {e}")
