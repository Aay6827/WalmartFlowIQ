import os

from .app import create_app
from .client import HttpFeatureClient


def get_app():
    return create_app(
        HttpFeatureClient(os.getenv("FEATURE_URL", "http://127.0.0.1:34001")),
        model_dir=os.getenv("MODEL_DIR", "data/models"),
    )