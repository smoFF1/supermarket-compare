"""Basket optimization package (`engine`, `schemas`, `service`).

Kept free of eager DB imports so `from app.optimizer.engine import optimize_matrix`
never loads SQLAlchemy or psycopg.
"""

from __future__ import annotations
