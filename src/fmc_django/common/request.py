"""Data read from the HTTP request."""


def get_client_ip(request) -> str:
    """Return the IP of the client: first `X-Forwarded-For`, then `X-Real-IP`, then `REMOTE_ADDR`."""
    # Sicuro solo se il proxy davanti (nginx) riscrive XFF; senza proxy fidato sarebbe
    # falsificabile (aggiramento del limite ai tentativi). Più proxy in catena → serve `NUM_PROXIES`.
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR", "unknown")
