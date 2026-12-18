import uvicorn

from app.schemas.signaling import MAX_SIGNAL_BYTES


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app", host="127.0.0.1", proxy_headers=False,
        ws="wsproto", ws_max_size=MAX_SIGNAL_BYTES, workers=1,
    )
