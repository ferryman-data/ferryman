from fastapi import FastAPI


def create_app() -> FastAPI:
    app = FastAPI(title="DataRoute API", version="0.1.0")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    return app
