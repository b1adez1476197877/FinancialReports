import os

from .app import clients, create_app


app = create_app(dev_frontend=os.getenv("PAYMENTS_DEV_FRONTEND") == "1")

__all__ = ["app", "clients", "create_app"]
