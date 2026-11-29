def send_with_retry(send, max_attempts: int = 3):
    """Call the supplied transport and propagate the last transient error on exhaustion."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be positive")
    last_error = None
    for _ in range(max_attempts + 1):
        try:
            return send()
        except (ConnectionError, TimeoutError) as error:
            last_error = error
    raise last_error
