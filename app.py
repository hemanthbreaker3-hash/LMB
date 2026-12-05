import os
import uvicorn
from fastapi import FastAPI

app = FastAPI(title="LMB Health")


@app.get("/")
@app.get("/health")
async def health():
    return {"status": "ok", "service": "lmb"}


if __name__ == "__main__":
    port = int(os.environ.get("PORT", os.environ.get("BASE_URL_PORT", 8080)))
    uvicorn.run(app, host="0.0.0.0", port=port)
