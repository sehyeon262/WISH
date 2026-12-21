"""태극 1장 자산의 프로세스 내부 캐시."""

from functools import lru_cache, wraps
from threading import Lock


def asset_cache(*, maxsize: int | None):
    """로더마다 캐시 조회와 최초 생성을 함께 보호한다. 추론은 잠그지 않는다."""
    def decorate(load):
        cached = lru_cache(maxsize=maxsize)(load)
        lock = Lock()

        @wraps(load)
        def get(*args, **kwargs):
            # lru_cache 내부에서만 잠그면 첫 결과를 기다리는 다른 호출도 파일을 읽는다.
            with lock:
                return cached(*args, **kwargs)

        def clear():
            with lock:
                cached.cache_clear()

        get.cache_clear = clear
        get.cache_info = cached.cache_info
        get.cache_parameters = cached.cache_parameters
        return get

    return decorate
