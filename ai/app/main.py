import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import settings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """카메라 분석과 /score의 자료를 독립적으로 준비한다."""
    from app.models.taegeuk1.loader import load_all_models
    from app.services.taekwondo.scoring.resources import preload_resources
    from app.services.taekwondo.stgcn_taegeuk1 import load_taegeuk1_resources

    # 게임의 input_normalized=False 경로는 ST-GCN 가중치를 사용하지 않는다.
    tasks = [("동작 분석 기준 자료", load_taegeuk1_resources)]
    if settings.taekwondo_score_preload:
        tasks.extend([("LSTM 가중치", load_all_models), ("채점 템플릿과 통계", preload_resources)])

    for label, prepare in tasks:
        try:
            prepare()
            logger.info("태극 1장 %s 준비 완료", label)
        except Exception:
            # 예외는 캐시에 저장되지 않는다. 실패한 종류만 요청 시 다시 시도한다.
            logger.warning("태극 1장 %s 준비 실패, 요청 시 재시도", label, exc_info=True)

    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(api_router, prefix="/api/v1")
    return app


app = create_app()
