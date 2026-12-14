import logging
import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
LOG = logging.getLogger("vmapgrowth")


class Config(dict):
    def path(self, rel):
        p = Path(rel)
        return p if p.is_absolute() else ROOT / p


def load(path=None):
    path = Path(path) if path else ROOT / "config.yaml"
    with open(path, encoding="utf-8") as f:
        cfg = Config(yaml.safe_load(f))
    data = cfg.path(cfg["data_dir"])
    for sub in ("osm", "vmap", "regions", "snapshots", "logs", "tmp"):
        (data / sub).mkdir(parents=True, exist_ok=True)
    return cfg


def setup_logging(cfg, verbose=False):
    import sys
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    log_file = cfg.path(cfg["data_dir"]) / "logs" / "vmapgrowth.log"
    fmt = "%(asctime)s %(levelname)s %(message)s"
    handlers = [logging.StreamHandler(), logging.FileHandler(log_file, encoding="utf-8")]
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, format=fmt, handlers=handlers)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def env_token(cfg):
    name = cfg["vmap"].get("token_env") or ""
    return os.environ.get(name) if name else None
