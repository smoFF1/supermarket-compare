from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import numpy as np
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.db import engine as global_sqlalchemy_engine
from app.main import app
from app.optimizer.engine import SingleStorePlan, TwoStorePlan, optimize_matrix
from app.optimizer.schemas import (
    BasketOptimizeRequest,
    CategoryFiltersIn,
    CategoryItemIn,
    ExactBarcodeItemIn,
)
from app.optimizer.service import (
    BLOCKED_SUBSTITUTION_CATEGORIES,
    CandidateStoreRow,
    ProductMeta,
    StoreOffer,
    build_cost_matrix,
    can_auto_substitute_original,
    filter_suspect_mismatch_barcodes,
    matches_category_filters,
    nis_to_agorot,
    preserves_dietary_and_key_attributes,
    resolve_exact_barcode_item,
    select_category_item_offer,
    select_substitute_for_exact_item,
)
from tests.test_etl_and_api_m1 import isolated_test_db  # noqa: F401


# ===========================================================================
# A. Pure NumPy `engine.py` tests (zero DB imports / zero DB access)
# ===========================================================================


class TestAEnginePureNumPy:
    def test_a00_engine_module_has_zero_db_imports(self) -> None:
        import ast
        from pathlib import Path

        import app.optimizer.engine as eng_mod

        tree = ast.parse(Path(eng_mod.__file__).read_text(encoding="utf-8"))
        imported_roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".")[0])
        for forbidden in ("sqlalchemy", "psycopg", "fastapi", "geoalchemy2", "alembic"):
            assert forbidden not in imported_roots

    def test_a01_travel_penalty_zero_vs_nonzero(self) -> None:
        # Store 10: [1000, 1000] = 2000; Store 20: [800, 1300] = 2100
        # Split (10, 20): item 0 -> Store 20 (800), item 1 -> Store 10 (1000) => subtotal 1800 (gross savings 200)
        costs = np.array([[1000, 1000], [800, 1300]], dtype=np.int64)
        mask = np.ones((2, 2), dtype=np.bool_)

        res_zero = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[10, 20],
            distances_km=[1.0, 2.0],
            chain_ids=["C1", "C2"],
            max_stores=2,
            travel_penalty_agorot=0,
            missing_policy="SUBSTITUTE",
        )
        assert res_zero.recommendation == "SPLIT"
        assert res_zero.gross_savings_agorot == 200
        assert res_zero.net_savings_agorot == 200
        assert res_zero.best_two_store_split is not None
        assert res_zero.best_two_store_split.total_agorot == 1800

        # Penalty = 200 agorot => net_savings == 0 => SINGLE_STORE (requires strictly positive net_savings > 0)
        res_exact_tie = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[10, 20],
            distances_km=[1.0, 2.0],
            chain_ids=["C1", "C2"],
            max_stores=2,
            travel_penalty_agorot=200,
            missing_policy="SUBSTITUTE",
        )
        assert res_exact_tie.recommendation == "SINGLE_STORE"
        assert res_exact_tie.gross_savings_agorot == 200
        assert res_exact_tie.net_savings_agorot == 0

        # Penalty = 500 agorot => net_savings == -300 => SINGLE_STORE
        res_high_pen = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[10, 20],
            distances_km=[1.0, 2.0],
            chain_ids=["C1", "C2"],
            max_stores=2,
            travel_penalty_agorot=500,
            missing_policy="SUBSTITUTE",
        )
        assert res_high_pen.recommendation == "SINGLE_STORE"
        assert res_high_pen.gross_savings_agorot == 200
        assert res_high_pen.net_savings_agorot == -300

    def test_a02_integer_agorot_precision_no_float_rounding_split(self) -> None:
        # 19.90 + 9.90 = 29.80 (2980 agorot) vs split 19.80 + 9.90 + 0.10 penalty = 2980 agorot
        # In IEEE float: (19.90 - 19.80) - 0.10 == 1.4155e-15 > 0! In int64 agorot: 10 - 10 == 0 (no false split).
        costs = np.array(
            [
                [nis_to_agorot("19.90"), nis_to_agorot("9.90")],
                [nis_to_agorot("19.80"), nis_to_agorot("10.50")],
            ],
            dtype=np.int64,
        )
        mask = np.ones((2, 2), dtype=np.bool_)
        res = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[1, 2],
            distances_km=[1.2, 1.5],
            chain_ids=["C1", "C2"],
            max_stores=2,
            travel_penalty_agorot=nis_to_agorot("0.10"),
            missing_policy="STRICT",
        )
        assert res.gross_savings_agorot == 10
        assert res.net_savings_agorot == 0
        assert res.recommendation == "SINGLE_STORE"

    def test_a03_no_empty_store_after_assignment_and_equal_price_ties(self) -> None:
        # Equal prices on all items: closer store (store_id=20, dist=0.8km) takes all items,
        # leaving store_id=10 (dist=2.5km) with 0 items after assignment => pair is invalid!
        costs = np.array([[500, 700, 900], [500, 700, 900]], dtype=np.int64)
        mask = np.ones((2, 3), dtype=np.bool_)
        res = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[10, 20],
            distances_km=[2.5, 0.8],
            chain_ids=["C1", "C2"],
            max_stores=2,
            travel_penalty_agorot=0,
            missing_policy="SUBSTITUTE",
        )
        assert res.recommendation == "SINGLE_STORE"
        assert res.best_single_store is not None
        assert res.best_single_store.store_id == 20
        assert res.best_two_store_split is None

    def test_a04_deterministic_ties_across_stores_and_within_pairs(self) -> None:
        # Row 0 (store_id=30, dist=1.5): [1000, 400, 600]
        # Row 1 (store_id=25, dist=1.5): [400, 1000, 600]
        # Item 0 cheaper at id=25, Item 1 cheaper at id=30, Item 2 tied at 600 => equal distance, smaller store_id (25) wins Item 2!
        costs = np.array(
            [
                [1000, 400, 600],  # store_id=30, dist=1.5
                [400, 1000, 600],  # store_id=25, dist=1.5
            ],
            dtype=np.int64,
        )
        mask = np.ones((2, 3), dtype=np.bool_)
        res = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[30, 25],  # deliberately passed in reverse store_id order
            distances_km=[1.5, 1.5],
            chain_ids=["CB", "CA"],
            max_stores=2,
            travel_penalty_agorot=0,
            missing_policy="STRICT",
        )
        assert res.recommendation == "SPLIT"
        assert res.best_single_store is not None
        assert res.best_single_store.store_id == 25  # tie-broken by store_id ASC
        assert res.best_two_store_split is not None
        assert res.best_two_store_split.store_1_id == 25
        assert res.best_two_store_split.store_2_id == 30
        assert res.best_two_store_split.store_1_item_indices == (0, 2)
        assert res.best_two_store_split.store_2_item_indices == (1,)

    def test_a05_pair_ranking_tie_breakers(self) -> None:
        # Pair (10, 40) dist_sum = 2.0 + 1.0 = 3.0, total = 1500;
        # Pair (20, 30) dist_sum = 1.5 + 1.5 = 3.0, total = 1500;
        # Cross-pair (10, 30) has dist_sum = 2.0 + 1.5 = 3.5 (> 3.0), and (40, 20) has dist_sum = 2.5 but costs 500+2000=2500!
        #Wait: let's make (40, 20) cost > 1500 by putting cheap item 1 on id=10 (dist=2.0) and cheap item 0 on id=40 (dist=1.0),
        # and cheap item 0 on id=20 (dist=1.5) and cheap item 1 on id=30 (dist=1.5):
        # - Pair (40, 10): dist_sum = 1.0 + 2.0 = 3.0, cost = 500 + 1000 = 1500, min_id = 10
        # - Pair (20, 30): dist_sum = 1.5 + 1.5 = 3.0, cost = 500 + 1000 = 1500, min_id = 20
        # - Pair (40, 30): dist_sum = 1.0 + 1.5 = 2.5, give id=30 slightly higher cost? No: give 3 items so only (10,40) and (20,30) cover all 3!
        costs = np.array(
            [
                [500, 2000, 500],  # id=10, dist=2.0 (covers 0, 2)
                [2000, 1000, 0],   # id=40, dist=1.0 (covers 1 only) => Pair (10, 40) covers 3/3, cost=2000, dist_sum=3.0
                [500, 2000, 0],    # id=20, dist=1.5 (covers 0 only)
                [2000, 1000, 500], # id=30, dist=1.5 (covers 1, 2) => Pair (20, 30) covers 3/3, cost=2000, dist_sum=3.0
            ],
            dtype=np.int64,
        )
        # Note: cross-pair (10, 30) has dist_sum = 2.0 + 1.5 = 3.5 > 3.0; cross-pair (40, 20) covers only 2/3 items!
        mask = np.array(
            [
                [True, False, True],
                [False, True, False],
                [True, False, False],
                [False, True, True],
            ],
            dtype=np.bool_,
        )
        res = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[10, 40, 20, 30],
            distances_km=[2.0, 1.0, 1.5, 1.5],
            chain_ids=["C1", "C2", "C3", "C4"],
            max_stores=2,
            travel_penalty_agorot=0,
            missing_policy="STRICT",
        )
        assert res.best_two_store_split is not None
        assert sorted((res.best_two_store_split.store_1_id, res.best_two_store_split.store_2_id)) == [10, 40]

    def test_a06_coverage_first_ranking(self) -> None:
        # 4-item basket under SUBSTITUTE (>=70% => 3 or 4 items eligible):
        # Store 1 covers 4/4 for 9000 agorot; Store 2 covers 3/4 for 1500 agorot.
        # Primary winner must be Store 1 (coverage-first).
        costs = np.array(
            [
                [2000, 2000, 2500, 2500],
                [500, 500, 500, 0],
            ],
            dtype=np.int64,
        )
        mask = np.array(
            [
                [True, True, True, True],
                [True, True, True, False],
            ],
            dtype=np.bool_,
        )
        res = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[1, 2],
            distances_km=[2.0, 0.5],
            chain_ids=["BOUTIQUE", "DISCOUNT"],
            max_stores=1,
            travel_penalty_agorot=0,
            missing_policy="SUBSTITUTE",
        )
        assert res.recommendation == "SINGLE_STORE"
        assert res.best_single_store is not None
        assert res.best_single_store.store_id == 1
        assert res.best_single_store.covered_count == 4

    def test_a07_split_for_coverage_when_best_single_is_none(self) -> None:
        # 4-item basket: Store 1 has items {0, 1} (50% < 70%), Store 2 has items {2, 3} (50% < 70%).
        # Neither single store is eligible, but Pair (1, 2) covers 4/4 (100%).
        costs = np.array(
            [
                [1000, 1000, 0, 0],
                [0, 0, 1200, 1200],
            ],
            dtype=np.int64,
        )
        mask = np.array(
            [
                [True, True, False, False],
                [False, False, True, True],
            ],
            dtype=np.bool_,
        )
        res = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[1, 2],
            distances_km=[1.0, 2.0],
            chain_ids=["C1", "C2"],
            max_stores=2,
            travel_penalty_agorot=500,
            missing_policy="SUBSTITUTE",
        )
        assert res.recommendation == "SPLIT_FOR_COVERAGE"
        assert res.best_single_store is None
        assert res.best_two_store_split is not None
        assert res.best_two_store_split.covered_count == 4
        assert res.gross_savings_agorot is None
        assert res.net_savings_agorot is None
        assert [s.store_id for s in res.low_coverage_stores] == [1, 2]

    def test_a08_split_for_coverage_when_pair_exceeds_single_coverage(self) -> None:
        # 4-item basket: Store 1 covers 3/4 (75% >= 70%) for 3000 agorot;
        # Store 2 covers only item 3 (25% < 70%) for 2000 agorot.
        # Pair (1, 2) covers 4/4 for 5000 + 1000 = 6000 (> 3000), yet wins SPLIT_FOR_COVERAGE with null savings.
        costs = np.array(
            [
                [1000, 1000, 1000, 0],
                [0, 0, 0, 2000],
            ],
            dtype=np.int64,
        )
        mask = np.array(
            [
                [True, True, True, False],
                [False, False, False, True],
            ],
            dtype=np.bool_,
        )
        res = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[1, 2],
            distances_km=[1.0, 1.5],
            chain_ids=["C1", "C2"],
            max_stores=2,
            travel_penalty_agorot=1000,
            missing_policy="SUBSTITUTE",
        )
        assert res.recommendation == "SPLIT_FOR_COVERAGE"
        assert res.best_single_store is not None
        assert res.best_single_store.covered_count == 3
        assert res.best_two_store_split is not None
        assert res.best_two_store_split.covered_count == 4
        assert res.gross_savings_agorot is None
        assert res.net_savings_agorot is None

    def test_a09_same_set_split_not_corrupted_by_cheaper_different_set_pair(self) -> None:
        # Scenario 1: Store 1 covers 10/10 items @ 1000 each = 10000 agorot (cheaper per item than Store 2 & 3).
        # Store 2 covers {0..3} @ 1100; Store 3 covers {4..7} @ 1100.
        # Pairs (1, 2) and (1, 3) assign 0 items to Store 2/3 (rejected as empty-store!).
        # Only valid eligible pair is (2, 3) covering 8/10 items (different set!) for 8800 < 10000.
        # Engine MUST NOT report a bogus SPLIT or bogus positive savings from dropping 2 items!
        costs_s1 = np.zeros((3, 10), dtype=np.int64)
        mask_s1 = np.zeros((3, 10), dtype=np.bool_)
        costs_s1[0, :] = 1000
        mask_s1[0, :] = True
        costs_s1[1, 0:4] = 1100
        mask_s1[1, 0:4] = True
        costs_s1[2, 4:8] = 1100
        mask_s1[2, 4:8] = True

        res_no_bogus = optimize_matrix(
            cost_agorot=costs_s1,
            valid_mask=mask_s1,
            store_ids=[1, 2, 3],
            distances_km=[1.0, 1.2, 1.4],
            chain_ids=["C1", "C2", "C3"],
            max_stores=2,
            travel_penalty_agorot=0,
            missing_policy="SUBSTITUTE",
        )
        assert res_no_bogus.recommendation == "SINGLE_STORE"
        assert res_no_bogus.gross_savings_agorot is None
        assert res_no_bogus.net_savings_agorot is None
        assert len(res_no_bogus.partial_coverage_alternatives) == 1

        # Scenario 2: Same-set partial basket (items {0..7} stocked, items {8, 9} unpriced).
        # Store 1 covers {0..7} @ 1000 = 8000; Store 2 covers {4..7} @ 500 => same-set Pair (1, 2) = 6000 + 500 = 6500.
        costs_s2 = np.zeros((2, 10), dtype=np.int64)
        mask_s2 = np.zeros((2, 10), dtype=np.bool_)
        costs_s2[0, 0:8] = 1000
        mask_s2[0, 0:8] = True
        costs_s2[1, 4:8] = 500
        mask_s2[1, 4:8] = True

        res_same = optimize_matrix(
            cost_agorot=costs_s2,
            valid_mask=mask_s2,
            store_ids=[1, 2],
            distances_km=[1.0, 1.2],
            chain_ids=["C1", "C2"],
            max_stores=2,
            travel_penalty_agorot=500,
            missing_policy="SUBSTITUTE",
        )
        assert res_same.recommendation == "SPLIT"
        assert res_same.best_two_store_split is not None
        assert (res_same.best_two_store_split.store_1_id, res_same.best_two_store_split.store_2_id) == (1, 2)
        assert res_same.gross_savings_agorot == 2000
        assert res_same.net_savings_agorot == 1500

    def test_a10_strict_vs_substitute_and_low_coverage_single_stores_only(self) -> None:
        # 10-item basket: Store 1 covers 9/10, Store 2 covers 5/10, Store 3 covers 4/10 (Pair 2+3 covers 6/10 < 70%).
        costs = np.full((3, 10), 500, dtype=np.int64)
        mask = np.zeros((3, 10), dtype=np.bool_)
        mask[0, 0:9] = True
        mask[1, 0:5] = True
        mask[2, 2:6] = True

        res_sub = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[1, 2, 3],
            distances_km=[1.0, 2.0, 3.0],
            chain_ids=["C1", "C2", "C3"],
            max_stores=2,
            travel_penalty_agorot=0,
            missing_policy="SUBSTITUTE",
        )
        assert res_sub.recommendation == "SINGLE_STORE"
        assert res_sub.best_single_store is not None and res_sub.best_single_store.store_id == 1
        # Only single stores 2 and 3 (<70%) appear in low_coverage_stores, ordered by covered_count DESC
        assert [s.store_id for s in res_sub.low_coverage_stores] == [2, 3]
        assert all(isinstance(s, SingleStorePlan) for s in res_sub.low_coverage_stores)

        res_strict = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[1, 2, 3],
            distances_km=[1.0, 2.0, 3.0],
            chain_ids=["C1", "C2", "C3"],
            max_stores=2,
            travel_penalty_agorot=0,
            missing_policy="STRICT",
        )
        assert res_strict.recommendation == "NO_VALID_STORE"
        assert res_strict.best_single_store is None
        assert res_strict.best_two_store_split is None
        assert [s.store_id for s in res_strict.low_coverage_stores] == [1, 2, 3]

    def test_a11_partial_coverage_alternatives_chain_pair_dedup_and_missing_items(self) -> None:
        # 10-item basket (SUBSTITUTE), travel_penalty_agorot = 8000:
        # Store 1 (WINNER_CHAIN): 10/10 items @ 1400 each = 14000 agorot (SINGLE_STORE primary winner).
        # Pair (Store 4 CHAIN_B {0..4}@300 + Store 5 CHAIN_C {5..8}@300): 9/10 items = 2700 + 8000 = 10700 (Slot 1).
        # Store 2 (CHAIN_A #1): 9/10 items @ 1200 = 10800 (Slot 2).
        # Pair (Store 6 CHAIN_C {5..8}@300 + Store 7 CHAIN_B {0..4}@350): 9/10 items = 2950 + 8000 = 10950 -> deduped {CHAIN_B, CHAIN_C}!
        # Store 3 (CHAIN_A #2): 9/10 items @ 1250 = 11250 -> deduped CHAIN_A!
        # Store 8 (CHAIN_D): 8/10 items @ 1000 = 8000 (Slot 3; cross-pair 8+5 costs 14200 > 14000).
        # Store 9 (CHAIN_E): 7/10 items @ 1000 = 7000 -> capped out (top 3 only; cross-pair 9+5 covers 9 items for 14200 > 14000).
        costs = np.zeros((9, 10), dtype=np.int64)
        mask = np.zeros((9, 10), dtype=np.bool_)

        costs[0, :] = 1400
        mask[0, :] = True

        costs[1, 0:9] = 1200
        mask[1, 0:9] = True

        costs[2, 0:9] = 1250
        mask[2, 0:9] = True

        costs[3, 0:5] = 300
        mask[3, 0:5] = True
        costs[4, 5:9] = 300
        mask[4, 5:9] = True

        costs[5, 5:9] = 300
        mask[5, 5:9] = True
        costs[6, 0:5] = 350
        mask[6, 0:5] = True

        costs[7, 0:8] = 1000
        mask[7, 0:8] = True

        costs[8, 0:7] = 1000
        mask[8, 0:7] = True

        res = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[1, 2, 3, 4, 5, 6, 7, 8, 9],
            distances_km=[1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8],
            chain_ids=[
                "WINNER_CHAIN",
                "CHAIN_A",
                "CHAIN_A",
                "CHAIN_B",
                "CHAIN_C",
                "CHAIN_C",
                "CHAIN_B",
                "CHAIN_D",
                "CHAIN_E",
            ],
            max_stores=2,
            travel_penalty_agorot=8000,
            missing_policy="SUBSTITUTE",
        )
        assert res.recommendation == "SINGLE_STORE"
        assert res.best_single_store is not None and res.best_single_store.total_agorot == 14000
        assert len(res.partial_coverage_alternatives) == 3

        alt0, alt1, alt2 = res.partial_coverage_alternatives
        # 1st: 9 items, 10700 agorot, Pair {CHAIN_B, CHAIN_C} (stores 4 & 5)
        assert isinstance(alt0, TwoStorePlan)
        assert (alt0.store_1_id, alt0.store_2_id) == (4, 5)
        assert alt0.is_partial_coverage is True
        assert alt0.missing_item_indices == (9,)

        # 2nd: 9 items, 10800 agorot, Single CHAIN_A (store 2; store 3 & reversed pair 6+7 deduped!)
        assert isinstance(alt1, SingleStorePlan)
        assert alt1.store_id == 2
        assert alt1.is_partial_coverage is True
        assert alt1.missing_item_indices == (9,)

        # 3rd: 8 items, 8000 agorot, Single CHAIN_D (store 8; store 9 capped out at top 3)
        assert isinstance(alt2, SingleStorePlan)
        assert alt2.store_id == 8
        assert alt2.is_partial_coverage is True
        assert alt2.missing_item_indices == (8, 9)

    def test_a12_unpriced_items_on_valid_and_no_valid_store_and_max_stores_one(self) -> None:
        # Empty candidate stores => NO_VALID_STORE, all items unpriced
        empty_res = optimize_matrix(
            cost_agorot=np.zeros((0, 3), dtype=np.int64),
            valid_mask=np.zeros((0, 3), dtype=np.bool_),
            store_ids=[],
            distances_km=[],
            chain_ids=[],
            max_stores=2,
            travel_penalty_agorot=0,
            missing_policy="SUBSTITUTE",
        )
        assert empty_res.recommendation == "NO_VALID_STORE"
        assert empty_res.unpriced_item_indices == (0, 1, 2)

        # Valid winner with 1 globally unpriced item (index 3) and max_stores=1 (no split evaluated)
        costs = np.array(
            [
                [1000, 1000, 1000, 0],
                [500, 2000, 500, 0],
            ],
            dtype=np.int64,
        )
        mask = np.array(
            [
                [True, True, True, False],
                [True, True, True, False],
            ],
            dtype=np.bool_,
        )
        res_m1 = optimize_matrix(
            cost_agorot=costs,
            valid_mask=mask,
            store_ids=[1, 2],
            distances_km=[1.0, 1.2],
            chain_ids=["C1", "C2"],
            max_stores=1,
            travel_penalty_agorot=0,
            missing_policy="SUBSTITUTE",
        )
        assert res_m1.recommendation == "SINGLE_STORE"
        assert res_m1.best_two_store_split is None
        assert res_m1.unpriced_item_indices == (3,)


# ===========================================================================
# B. Pure `service.py` helper tests (zero DB access)
# ===========================================================================


class TestBServiceHelpersPure:
    @pytest.mark.parametrize(
        "blocked_cat",
        [*sorted(BLOCKED_SUBSTITUTION_CATEGORIES), None],
    )
    def test_b01_blocked_substitution_categories_and_unsafe_originals(self, blocked_cat: str | None) -> None:
        orig = ProductMeta(
            barcode="7290000000015",
            display_name="מוצר מקור",
            category_slug=blocked_cat,
            normalized_amount=Decimal("500"),
            normalized_unit="ml",
            pack_count=1,
        )
        assert can_auto_substitute_original(orig) is False
        cand = ProductMeta(
            barcode="7290000000022",
            display_name="מוצר חלופי",
            category_slug=blocked_cat,
            normalized_amount=Decimal("500"),
            normalized_unit="ml",
            pack_count=1,
        )
        item = ExactBarcodeItemIn(item_type="EXACT_BARCODE", barcode=orig.barcode, quantity=2)
        sub = select_substitute_for_exact_item(
            item=item,
            original=orig,
            store_category_offers=[StoreOffer(store_id=1, barcode=cand.barcode, price_agorot=990, product=cand)],
        )
        assert sub is None

    def test_b02_skip_substitution_when_original_conflict_needs_review_or_missing_size(self) -> None:
        for bad_orig in (
            ProductMeta(
                barcode="7290000000015",
                display_name="קונפליקט גודל",
                category_slug="dairy_milk",
                normalized_amount=Decimal("1000"),
                normalized_unit="ml",
                size_conflict=True,
            ),
            ProductMeta(
                barcode="7290000000015",
                display_name="ממתין לבדיקה",
                category_slug="dairy_milk",
                normalized_amount=Decimal("1000"),
                normalized_unit="ml",
                classification_status="NEEDS_REVIEW",
            ),
            ProductMeta(
                barcode="7290000000015",
                display_name="ללא כמות",
                category_slug="dairy_milk",
                normalized_amount=None,
                normalized_unit="ml",
            ),
            ProductMeta(
                barcode="7290000000015",
                display_name="ללא יחידה",
                category_slug="dairy_milk",
                normalized_amount=Decimal("1000"),
                normalized_unit=None,
            ),
        ):
            assert can_auto_substitute_original(bad_orig) is False

    def test_b03_dietary_and_attribute_preservation_rejects_null_or_mismatch(self) -> None:
        # True dietary flags must remain True (null/missing/False rejected)
        for flag in ("gluten_free", "lactose_free", "sugar_free"):
            assert preserves_dietary_and_key_attributes({flag: True}, {}) is False
            assert preserves_dietary_and_key_attributes({flag: True}, {flag: None}) is False
            assert preserves_dietary_and_key_attributes({flag: True}, {flag: False}) is False
            assert preserves_dietary_and_key_attributes({flag: True}, {flag: True}) is True
            # False on original does not forbid True on candidate
            assert preserves_dietary_and_key_attributes({flag: False}, {flag: True}) is True

        # fat_percent: candidate null/missing or unequal rejected; 3 vs 3.0 accepted
        assert preserves_dietary_and_key_attributes({"fat_percent": 3}, {}) is False
        assert preserves_dietary_and_key_attributes({"fat_percent": 3}, {"fat_percent": None}) is False
        assert preserves_dietary_and_key_attributes({"fat_percent": 3}, {"fat_percent": 1}) is False
        assert preserves_dietary_and_key_attributes({"fat_percent": 3}, {"fat_percent": 3.0}) is True

        # diet_type: candidate null/missing or different rejected; normalized match accepted
        assert preserves_dietary_and_key_attributes({"diet_type": "טבעוני"}, {}) is False
        assert preserves_dietary_and_key_attributes({"diet_type": "טבעוני"}, {"diet_type": None}) is False
        assert preserves_dietary_and_key_attributes({"diet_type": "טבעוני"}, {"diet_type": "צמחוני"}) is False
        assert preserves_dietary_and_key_attributes({"diet_type": "טבעוני"}, {"diet_type": ' "טבעוני" '}) is True

    def test_b04_substitution_25_percent_inclusive_window_and_tie_break(self) -> None:
        # Original: 400g => inclusive window 300g..500g
        orig = ProductMeta(
            barcode="7290000010007",
            display_name="גבינה 400 גרם",
            category_slug="dairy_cheese",
            normalized_amount=Decimal("400"),
            normalized_unit="g",
            attributes={"fat_percent": 5},
        )
        c_too_small = ProductMeta(
            barcode="7290000010014",
            display_name="גבינה 299 גרם",
            category_slug="dairy_cheese",
            normalized_amount=Decimal("299"),
            normalized_unit="g",
            attributes={"fat_percent": 5},
        )
        c_min_edge = ProductMeta(
            barcode="7290000010021",
            display_name="גבינה 300 גרם",
            category_slug="dairy_cheese",
            normalized_amount=Decimal("300"),
            normalized_unit="g",
            attributes={"fat_percent": 5},
        )
        c_max_edge = ProductMeta(
            barcode="7290000010038",
            display_name="גבינה 500 גרם",
            category_slug="dairy_cheese",
            normalized_amount=Decimal("500"),
            normalized_unit="g",
            attributes={"fat_percent": 5},
        )
        c_too_large = ProductMeta(
            barcode="7290000010045",
            display_name="גבינה 501 גרם",
            category_slug="dairy_cheese",
            normalized_amount=Decimal("501"),
            normalized_unit="g",
            attributes={"fat_percent": 5},
        )
        offers = [
            StoreOffer(store_id=1, barcode=c_too_small.barcode, price_agorot=300, product=c_too_small),
            # 300g @ 900 agorot => 3.00 NIS / 100g
            StoreOffer(store_id=1, barcode=c_min_edge.barcode, price_agorot=900, product=c_min_edge),
            # 500g @ 1500 agorot => 3.00 NIS / 100g (same price_per_100, higher store_price => loses tie-break!)
            StoreOffer(store_id=1, barcode=c_max_edge.barcode, price_agorot=1500, product=c_max_edge),
            StoreOffer(store_id=1, barcode=c_too_large.barcode, price_agorot=400, product=c_too_large),
        ]
        item = ExactBarcodeItemIn(item_type="EXACT_BARCODE", barcode=orig.barcode, quantity=3)
        res = select_substitute_for_exact_item(item, orig, offers)
        assert res is not None
        assert res.substituted is True
        assert res.chosen_product.barcode == c_min_edge.barcode
        assert res.original_product == orig
        assert res.cost_agorot == 900 * 3

    def test_b05_allow_substitute_false_vs_strict_policy_and_price_warning(self) -> None:
        orig = ProductMeta(
            barcode="7290000020006",
            display_name="חלב 3% 1 ליטר",
            category_slug="dairy_milk",
            normalized_amount=Decimal("1000"),
            normalized_unit="ml",
            size_conflict=True,  # still eligible for direct EXACT_BARCODE purchase!
        )
        sub_cand = ProductMeta(
            barcode="7290000020013",
            display_name="חלב חלופי 1 ליטר",
            category_slug="dairy_milk",
            normalized_amount=Decimal("1000"),
            normalized_unit="ml",
        )
        sub_offers = [StoreOffer(store_id=1, barcode=sub_cand.barcode, price_agorot=650, product=sub_cand)]

        # Direct offer with suspect mismatch => priced as store_price * quantity with price_warning=True
        direct_res = resolve_exact_barcode_item(
            item=ExactBarcodeItemIn(item_type="EXACT_BARCODE", barcode=orig.barcode, quantity=2),
            missing_policy="STRICT",
            direct_offer=StoreOffer(store_id=1, barcode=orig.barcode, price_agorot=710, product=orig),
            original_product=orig,
            store_category_offers=sub_offers,
            mismatch_barcodes={orig.barcode},
        )
        assert direct_res is not None
        assert direct_res.cost_agorot == 1420
        assert direct_res.substituted is False
        assert direct_res.price_warning is True

        # Missing in store: allow_substitute=True NEVER overrides global STRICT
        orig_clean = ProductMeta(
            barcode="7290000020020",
            display_name="חלב נקי 1 ליטר",
            category_slug="dairy_milk",
            normalized_amount=Decimal("1000"),
            normalized_unit="ml",
        )
        assert (
            resolve_exact_barcode_item(
                item=ExactBarcodeItemIn(
                    item_type="EXACT_BARCODE",
                    barcode=orig_clean.barcode,
                    quantity=1,
                    allow_substitute=True,
                ),
                missing_policy="STRICT",
                direct_offer=None,
                original_product=orig_clean,
                store_category_offers=sub_offers,
            )
            is None
        )

        # Missing in store: allow_substitute=False disables substitution under global SUBSTITUTE
        assert (
            resolve_exact_barcode_item(
                item=ExactBarcodeItemIn(
                    item_type="EXACT_BARCODE",
                    barcode=orig_clean.barcode,
                    quantity=1,
                    allow_substitute=False,
                ),
                missing_policy="SUBSTITUTE",
                direct_offer=None,
                original_product=orig_clean,
                store_category_offers=sub_offers,
            )
            is None
        )

    def test_b06_category_whole_package_ceil_and_unit_metric_switch(self) -> None:
        # Weight target (1000g): 400g @ 800 agorot (2.00/100g, ceil(1000/400)=3 packs => 2400)
        # beats 1000g @ 2100 agorot (2.10/100g, 1 pack => 2100) because selection key is price_per_100!
        p_400g = ProductMeta(
            barcode="7290000030005",
            display_name="פסטה 400 גרם",
            category_slug="pantry_pasta",
            normalized_amount=Decimal("400"),
            normalized_unit="g",
            pack_count=1,
        )
        p_1kg = ProductMeta(
            barcode="7290000030012",
            display_name="פסטה 1 קג",
            category_slug="pantry_pasta",
            normalized_amount=Decimal("1000"),
            normalized_unit="g",
            pack_count=4,  # higher pack_count so unit mode flips winner!
        )
        offers = [
            StoreOffer(store_id=1, barcode=p_400g.barcode, price_agorot=800, product=p_400g),
            StoreOffer(store_id=1, barcode=p_1kg.barcode, price_agorot=2100, product=p_1kg),
        ]

        res_weight = select_category_item_offer(
            CategoryItemIn(
                item_type="CATEGORY",
                category_slug="pantry_pasta",
                target_amount=1000,
                target_unit="g",
            ),
            offers,
        )
        assert res_weight is not None
        assert res_weight.chosen_product.barcode == p_400g.barcode
        assert res_weight.packs_to_buy == 3
        assert res_weight.cost_agorot == 2400

        # Unit target (target_amount=5, target_unit='unit'):
        # p_400g has pack_count=1 => 8.00 NIS/unit; p_1kg has pack_count=4 => 5.25 NIS/unit => p_1kg wins, ceil(5/4)=2 packs!
        res_unit = select_category_item_offer(
            CategoryItemIn(
                item_type="CATEGORY",
                category_slug="pantry_pasta",
                target_amount=5,
                target_unit="unit",
            ),
            offers,
        )
        assert res_unit is not None
        assert res_unit.chosen_product.barcode == p_1kg.barcode
        assert res_unit.packs_to_buy == 2
        assert res_unit.cost_agorot == 4200

    def test_b07_ml_target_on_g_default_category_butter_cream(self) -> None:
        # `dairy_butter_cream` default_unit is 'g', but contains both 200g butter ('g') and 250ml cream ('ml').
        butter_g = ProductMeta(
            barcode="7290000040004",
            display_name="חמאה 200 גרם",
            category_slug="dairy_butter_cream",
            normalized_amount=Decimal("200"),
            normalized_unit="g",
        )
        cream_ml = ProductMeta(
            barcode="7290000040011",
            display_name="שמנת מתוקה 38% 250 מל",
            category_slug="dairy_butter_cream",
            normalized_amount=Decimal("250"),
            normalized_unit="ml",
            attributes={"fat_percent": 38},
        )
        offers = [
            StoreOffer(store_id=1, barcode=butter_g.barcode, price_agorot=900, product=butter_g),
            StoreOffer(store_id=1, barcode=cream_ml.barcode, price_agorot=750, product=cream_ml),
        ]
        res = select_category_item_offer(
            CategoryItemIn(
                item_type="CATEGORY",
                category_slug="dairy_butter_cream",
                target_amount=500,
                target_unit="ml",
            ),
            offers,
        )
        assert res is not None
        assert res.chosen_product.barcode == cream_ml.barcode
        assert res.packs_to_buy == 2
        assert res.cost_agorot == 1500

    def test_b08_category_filters_inclusive_bounds_brands_and_attributes(self) -> None:
        prod = ProductMeta(
            barcode="7290000050003",
            display_name="יוגורט חלבון וניל 200 גרם",
            brand='תנובה GO',
            category_slug="dairy_protein_pudding",
            normalized_amount=Decimal("200"),
            normalized_unit="g",
            pack_count=1,
            attributes={"fat_percent": 0, "sugar_free": True, "flavor": "וניל"},
        )
        # Inclusive size bounds: 200 matches [200, 200], fails [201, 300] and [100, 199]
        assert matches_category_filters(prod, "g", CategoryFiltersIn(min_size=200, max_size=200)) is True
        assert matches_category_filters(prod, "g", CategoryFiltersIn(min_size=201, max_size=300)) is False
        assert matches_category_filters(prod, "g", CategoryFiltersIn(min_size=100, max_size=199)) is False

        # Brands OR-filter (normalized)
        assert matches_category_filters(prod, "g", CategoryFiltersIn(brands=[])) is True
        assert matches_category_filters(prod, "g", CategoryFiltersIn(brands=["שטראוס", "תנובה go"])) is True
        assert matches_category_filters(prod, "g", CategoryFiltersIn(brands=["יוטבתה"])) is False

        # Attributes AND-filter (null/missing fails match)
        assert (
            matches_category_filters(
                prod,
                "g",
                CategoryFiltersIn(attributes={"fat_percent": 0.0, "sugar_free": True, "flavor": ' "וניל" '}),
            )
            is True
        )
        assert (
            matches_category_filters(
                prod,
                "g",
                CategoryFiltersIn(attributes={"gluten_free": True}),  # missing on prod => False
            )
            is False
        )

    def test_b09_suspect_mismatch_parity_and_db_hide_parameters(self) -> None:
        # Privacy check on SQLAlchemy engine
        assert global_sqlalchemy_engine.hide_parameters is True

        # Listerine: high price ratio (price_ratio_suspect=True), but identical product names across chains => NOT mismatch!
        listerine = ProductMeta(
            barcode="3574661412345",
            display_name="מי פה ליסטרין מנטה 500 מל",
            category_slug="personal_care_hygiene",
            normalized_amount=Decimal("500"),
            normalized_unit="ml",
            price_ratio_suspect=True,
        )
        # Pack mismatch: price_ratio_suspect=True AND low token Jaccard (<0.35) => IS mismatch!
        pack_mismatch = ProductMeta(
            barcode="7290104912345",
            display_name="חטיף בוטנים",
            category_slug="snacks_salty",
            normalized_amount=Decimal("80"),
            normalized_unit="g",
            price_ratio_suspect=True,
        )
        # Internal barcode 729000000xxxx with price_ratio_suspect=True => IS mismatch!
        internal_bc = ProductMeta(
            barcode="7290000001234",
            display_name="מוצר פנימי",
            category_slug="snacks_salty",
            normalized_amount=Decimal("100"),
            normalized_unit="g",
            price_ratio_suspect=True,
        )
        mismatches = filter_suspect_mismatch_barcodes(
            [listerine, pack_mismatch, internal_bc],
            {
                listerine.barcode: ["מי פה ליסטרין מנטה 500 מל", 'ליסטרין מי פה מנטה 500 מ"ל'],
                pack_mismatch.barcode: ["במבה אסם 80 גרם", "מארז מסיבה 24 יחידות ביסלי גריל"],
                internal_bc.barcode: ["מוצר פנימי א", "מוצר פנימי א"],
            },
        )
        assert listerine.barcode not in mismatches
        assert pack_mismatch.barcode in mismatches
        assert internal_bc.barcode in mismatches

        # Also verify build_cost_matrix keeps listerine eligible while excluding pack_mismatch
        store = CandidateStoreRow(
            store_id=1,
            chain_id="C1",
            chain_name_he="רשת א",
            sub_chain_id="01",
            sub_chain_name=None,
            store_code="01",
            store_name="סניף 1",
            address_raw=None,
            city="חולון",
            distance_km=1.0,
            stale=False,
        )
        costs, valid, _ = build_cost_matrix(
            stores=[store],
            items=[
                CategoryItemIn(
                    item_type="CATEGORY",
                    category_slug="personal_care_hygiene",
                    target_amount=500,
                    target_unit="ml",
                ),
                CategoryItemIn(
                    item_type="CATEGORY",
                    category_slug="snacks_salty",
                    target_amount=100,
                    target_unit="g",
                ),
            ],
            missing_policy="SUBSTITUTE",
            products_by_barcode={},
            offers_by_store_barcode={},
            offers_by_store_category={
                (1, "personal_care_hygiene"): [
                    StoreOffer(store_id=1, barcode=listerine.barcode, price_agorot=1990, product=listerine)
                ],
                (1, "snacks_salty"): [
                    StoreOffer(store_id=1, barcode=pack_mismatch.barcode, price_agorot=490, product=pack_mismatch)
                ],
            },
            mismatch_barcodes=mismatches,
        )
        assert bool(valid[0, 0]) is True
        assert int(costs[0, 0]) == 1990
        assert bool(valid[0, 1]) is False


# ===========================================================================
# C. FastAPI + DB integration tests (validation + end-to-end PostGIS/SQL)
# ===========================================================================


def _valid_base_payload() -> dict[str, Any]:
    return {
        "location": {"lat": 32.0158, "lng": 34.7874},
        "items": [{"item_type": "EXACT_BARCODE", "barcode": "7290000066318", "quantity": 1}],
    }


class TestCApiAndDbIntegration:
    def test_c01_schema_defaults_and_client_item_id(self) -> None:
        req = BasketOptimizeRequest.model_validate(_valid_base_payload())
        assert req.location.radius_km == 5.0
        assert req.constraints.max_stores == 2
        assert req.constraints.travel_penalty_nis == 0.0
        assert req.constraints.missing_policy == "SUBSTITUTE"
        assert req.constraints.excluded_chain_ids == []
        assert isinstance(req.items[0], ExactBarcodeItemIn)
        assert req.items[0].allow_substitute is True

    @pytest.mark.parametrize(
        "bad_payload",
        [
            # extra="forbid" on root, location, constraints, item, filters
            {**_valid_base_payload(), "unexpected_root": 1},
            {"location": {"lat": 32.0, "lng": 34.7, "extra_loc": 1}, "items": _valid_base_payload()["items"]},
            {**_valid_base_payload(), "constraints": {"max_stores": 2, "unknown_flag": True}},
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [{"item_type": "EXACT_BARCODE", "barcode": "7290000066318", "extra_field": "x"}],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"extra_flt": 1},
                    }
                ],
            },
            # Hard bounds: items empty or > 60
            {"location": {"lat": 32.0, "lng": 34.7}, "items": []},
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {"item_type": "EXACT_BARCODE", "barcode": f"72900000{i:05d}", "quantity": 1}
                    for i in range(61)
                ],
            },
            # Location & constraints bounds
            {"location": {"lat": 95.0, "lng": 34.7}, "items": _valid_base_payload()["items"]},
            {"location": {"lat": 32.0, "lng": -181.0}, "items": _valid_base_payload()["items"]},
            {"location": {"lat": 32.0, "lng": 34.7, "radius_km": 0.4}, "items": _valid_base_payload()["items"]},
            {"location": {"lat": 32.0, "lng": 34.7, "radius_km": 50.1}, "items": _valid_base_payload()["items"]},
            {**_valid_base_payload(), "constraints": {"max_stores": 0}},
            {**_valid_base_payload(), "constraints": {"max_stores": 3}},
            {**_valid_base_payload(), "constraints": {"travel_penalty_nis": -1}},
            {**_valid_base_payload(), "constraints": {"travel_penalty_nis": 501}},
            {**_valid_base_payload(), "constraints": {"excluded_chain_ids": [f"C{i}" for i in range(21)]}},
            # EXACT_BARCODE validation (8 or 13 digits only, 1 <= quantity <= 99)
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [{"item_type": "EXACT_BARCODE", "barcode": "1234567", "quantity": 1}],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [{"item_type": "EXACT_BARCODE", "barcode": "729000006631A", "quantity": 1}],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [{"item_type": "EXACT_BARCODE", "barcode": "7290000066318", "quantity": 0}],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [{"item_type": "EXACT_BARCODE", "barcode": "7290000066318", "quantity": 100}],
            },
            # CATEGORY bounds, 'other' slug, min_size > max_size, brands > 20 / > 100 chars
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {"item_type": "CATEGORY", "category_slug": "other", "target_amount": 500, "target_unit": "g"}
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {"item_type": "CATEGORY", "category_slug": "dairy_milk", "target_amount": 0, "target_unit": "ml"}
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 100001,
                        "target_unit": "ml",
                    }
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {"item_type": "CATEGORY", "category_slug": "dairy_milk", "target_amount": 500, "target_unit": "kg"}
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"min_size": 1000, "max_size": 500},
                    }
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"brands": [f"B{i}" for i in range(21)]},
                    }
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"brands": ["x" * 101]},
                    }
                ],
            },
            # Attribute filter closed 8-key schema & strict type checks
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"attributes": {"unknown_attr": True}},
                    }
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"attributes": {"fat_percent": "3%"}},
                    }
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"attributes": {"fat_percent": True}},
                    }
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"attributes": {"gluten_free": "true"}},
                    }
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"attributes": {"gluten_free": 1}},
                    }
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"attributes": {"flavor": 123}},
                    }
                ],
            },
            # Duplicate EXACT_BARCODE and identical duplicate CATEGORY
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {"item_type": "EXACT_BARCODE", "barcode": "7290000066318", "quantity": 1},
                    {"item_type": "EXACT_BARCODE", "barcode": "7290000066318", "quantity": 2},
                ],
            },
            {
                "location": {"lat": 32.0, "lng": 34.7},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                    },
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 2000,
                        "target_unit": "ml",
                        "filters": {"brands": [], "attributes": {}},
                    },
                ],
            },
        ],
    )
    def test_c02_fastapi_422_payload_validation(self, bad_payload: dict[str, Any]) -> None:
        client = TestClient(app)
        resp = client.post("/api/v1/basket/optimize", json=bad_payload)
        assert resp.status_code == 422

    def _seed_m4_fixture_db(self, dsn: str) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        fresh_ts = now - dt.timedelta(hours=6)
        stale_ts = now - dt.timedelta(hours=96)  # > 72h => stale even on Shabbat/holidays
        active_promo_end = now + dt.timedelta(days=2)
        expired_promo_end = now - dt.timedelta(hours=2)

        with psycopg.connect(dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                # Categories (dairy_butter_cream has default_unit='g')
                for slug, name_he, unit in (
                    ("dairy_milk", "חלב", "ml"),
                    ("dairy_butter_cream", "חמאה ושמנת", "g"),
                    ("pantry_pasta", "פסטה", "g"),
                    ("other", "אחר", "unit"),
                ):
                    cur.execute(
                        """
                        INSERT INTO categories (slug, parent_slug, name_he, default_unit)
                        VALUES (%s, NULL, %s, %s)
                        ON CONFLICT (slug) DO UPDATE
                           SET name_he = EXCLUDED.name_he,
                               default_unit = EXCLUDED.default_unit;
                        """,
                        (slug, name_he, unit),
                    )

                # Chains: CHAIN_A (active), CHAIN_B (active), CHAIN_C (active), CHAIN_INACTIVE (is_active=FALSE)
                for cid, name_he, active in (
                    ("CHAIN_A", "רשת א", True),
                    ("CHAIN_B", "רשת ב", True),
                    ("CHAIN_C", "רשת ג", True),
                    ("CHAIN_INACTIVE", "רשת כבויה", False),
                ):
                    cur.execute(
                        """
                        INSERT INTO chains (chain_id, name_he, scraper_key, publish_cadence_hours, is_active)
                        VALUES (%s, %s, %s, 24, %s)
                        ON CONFLICT (chain_id) DO UPDATE SET is_active = EXCLUDED.is_active;
                        """,
                        (cid, name_he, cid.lower(), active),
                    )

                # Stores near Holon (32.0158, 34.7874):
                # 101: CHAIN_A, fresh, ~0.5km
                # 102: CHAIN_B, stale (>96h), ~1.2km
                # 103: CHAIN_C, fresh, ~1.8km (cheaper partial coverage 3/4 items for partial_coverage_alternatives)
                # 104: CHAIN_A, last_file_published_at IS NULL => must be excluded!
                # 105: CHAIN_INACTIVE, active store row on inactive chain => must be excluded!
                stores_seed = [
                    (101, "CHAIN_A", "001", "101", "סניף א חולון", 32.0165, 34.7880, True, fresh_ts),
                    (102, "CHAIN_B", "001", "102", "סניף ב חולון", 32.0220, 34.7920, True, stale_ts),
                    (103, "CHAIN_C", "001", "103", "סניף ג חסכוני", 32.0260, 34.7950, True, fresh_ts),
                    (104, "CHAIN_A", "001", "104", "סניף ללא קובץ", 32.0160, 34.7875, True, None),
                    (105, "CHAIN_INACTIVE", "001", "105", "סניף רשת כבויה", 32.0160, 34.7875, True, fresh_ts),
                ]
                for sid, cid, sub, code, sname, slat, slng, tracked, pub_ts in stores_seed:
                    cur.execute(
                        """
                        INSERT INTO stores (
                          id, chain_id, sub_chain_id, store_code, name, city,
                          location, match_quality, is_tracked, last_synced_at, last_file_published_at
                        )
                        VALUES (
                          %s, %s, %s, %s, %s, 'חולון',
                          ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
                          'precise', %s, %s, %s
                        );
                        """,
                        (sid, cid, sub, code, sname, slng, slat, tracked, now, pub_ts),
                    )

                # Products
                products_seed = [
                    # Milk 3% 1000ml (exact barcode stocked in 101 & 103, missing in 102 -> substituted by 7290000066325)
                    (
                        "7290000066318",
                        "חלב תנובה 3% 1 ליטר",
                        "חלב תנובה 3 1 ליטר",
                        "תנובה",
                        "dairy_milk",
                        Decimal("1000"),
                        "ml",
                        1,
                        '{"fat_percent": 3}',
                    ),
                    (
                        "7290000066325",
                        "חלב טרה 3% 1 ליטר",
                        "חלב טרה 3 1 ליטר",
                        "טרה",
                        "dairy_milk",
                        Decimal("1000"),
                        "ml",
                        1,
                        '{"fat_percent": 3}',
                    ),
                    (
                        "7290000066332",
                        "חלב תנובה 1% 1 ליטר",
                        "חלב תנובה 1 1 ליטר",
                        "תנובה",
                        "dairy_milk",
                        Decimal("1000"),
                        "ml",
                        1,
                        '{"fat_percent": 1}',
                    ),
                    # Pasta 400g (ceil(1000/400) = 3 packs)
                    (
                        "7290000077000",
                        "פסטה אסם 400 גרם",
                        "פסטה אסם 400 גרם",
                        "אסם",
                        "pantry_pasta",
                        Decimal("400"),
                        "g",
                        1,
                        "{}",
                    ),
                    # Sweet cream 250ml inside 'dairy_butter_cream' (whose default_unit='g')
                    (
                        "7290000088006",
                        "שמנת מתוקה 250 מל",
                        "שמנת מתוקה 250 מל",
                        "תנובה",
                        "dairy_butter_cream",
                        Decimal("250"),
                        "ml",
                        1,
                        '{"fat_percent": 38}',
                    ),
                    # Globally unstocked product (no rows in store_prices)
                    (
                        "7290000099002",
                        "מוצר נדיר שאינו במלאי",
                        "מוצר נדיר",
                        "מיוחד",
                        "pantry_pasta",
                        Decimal("500"),
                        "g",
                        1,
                        "{}",
                    ),
                ]
                for bc, dname, stext, brand, cslug, amt, unit, pcnt, attrs_json in products_seed:
                    cur.execute(
                        """
                        INSERT INTO products (
                          barcode, display_name, search_text, brand, category_slug,
                          normalized_amount, normalized_unit, pack_count,
                          size_source, size_conflict, price_ratio_suspect,
                          attributes, classification_status, classification_source
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'XML_FIELDS', FALSE, FALSE, %s::jsonb, 'DONE', 'DETERMINISTIC');
                        """,
                        (bc, dname, stext, brand, cslug, amt, unit, pcnt, attrs_json),
                    )

                # Store prices:
                # Store 101 (CHAIN_A): covers all 4 stocked items (expensive pasta & cream, cheap milk)
                # Store 102 (CHAIN_B): missing 7290000066318 (substitutes 7290000066325), much cheaper pasta & cream!
                # Store 103 (CHAIN_C): covers 3/4 stocked items (missing cream 7290000088006), very cheap!
                # Store 104 & 105: super cheap (1.00 NIS) to prove they are EXCLUDED by null published_at / inactive chain!
                prices_seed = [
                    # Store 101: milk3%=6.00 (x2=12), milk1%=6.00 (x1=6), pasta=9.00 (x3=27), cream=10.00 (x2=20) => single 65.00
                    (101, "7290000066318", Decimal("6.00")),
                    (101, "7290000066332", Decimal("6.00")),
                    (101, "7290000077000", Decimal("9.00")),
                    (101, "7290000088006", Decimal("10.00")),
                    # Store 102: sub milk3%=7.00 (x2=14), milk1%=7.00 (x1=7), pasta=5.00 (x3=15), cream=6.00 (x2=12) => best single 48.00
                    # Optimal split is (102 + 103): 103 takes milk3%(8) + milk1%(4) + pasta(12) = 24; 102 takes cream(12) => split 36.00 (savings 12.00 vs 48.00)!
                    (102, "7290000066325", Decimal("7.00")),
                    (102, "7290000066332", Decimal("7.00")),
                    (102, "7290000077000", Decimal("5.00")),
                    (102, "7290000088006", Decimal("6.00")),
                    # Store 103 (partial 3/4 stocked items, missing cream): milk3%=4.00(x2=8), milk1%=4.00(x1=4), pasta=4.00(x3=12) => 24.00
                    (103, "7290000066318", Decimal("4.00")),
                    (103, "7290000066332", Decimal("4.00")),
                    (103, "7290000077000", Decimal("4.00")),
                    # Excluded stores 104 & 105 (would dominate if not excluded)
                    (104, "7290000066318", Decimal("1.00")),
                    (104, "7290000066332", Decimal("1.00")),
                    (104, "7290000077000", Decimal("1.00")),
                    (104, "7290000088006", Decimal("1.00")),
                    (105, "7290000066318", Decimal("1.00")),
                    (105, "7290000066332", Decimal("1.00")),
                    (105, "7290000077000", Decimal("1.00")),
                    (105, "7290000088006", Decimal("1.00")),
                ]
                for sid, bc, pr in prices_seed:
                    cur.execute(
                        """
                        INSERT INTO store_prices (store_id, barcode, price, price_updated_at, last_seen_at)
                        VALUES (%s, %s, %s, %s, %s);
                        """,
                        (sid, bc, pr, now, now),
                    )

                # Promo flags:
                # Active general promo (club_id='0') on (101, 7290000066318)
                # Active club promo (club_id='2') on (102, 7290000077000)
                # EXPIRED general promo on (102, 7290000088006) => must be excluded!
                cur.execute(
                    """
                    INSERT INTO store_promo_flags (store_id, barcode, promo_id, club_id, description, ends_at, last_seen_at)
                    VALUES
                      (101, '7290000066318', 'P_GEN_ACTIVE', '0', 'מבצע חלב', %s, %s),
                      (102, '7290000077000', 'P_CLUB_ACTIVE', '2', 'מבצע מועדון פסטה', %s, %s),
                      (102, '7290000088006', 'P_EXPIRED', '0', 'מבצע שפג תוקפו', %s, %s);
                    """,
                    (active_promo_end, now, active_promo_end, now, expired_promo_end, now),
                )

    def test_c03_db_unknown_category_422_and_distinct_filtered_plus_ml_on_g_category_200(
        self, isolated_test_db: str  # noqa: F811
    ) -> None:
        self._seed_m4_fixture_db(isolated_test_db)
        client = TestClient(app)

        # Unknown category_slug => 422
        resp_unknown = client.post(
            "/api/v1/basket/optimize",
            json={
                "location": {"lat": 32.0158, "lng": 34.7874, "radius_km": 5},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "non_existent_category_xyz",
                        "target_amount": 500,
                        "target_unit": "g",
                    }
                ],
            },
        )
        assert resp_unknown.status_code == 422

        # Same category_slug ('dairy_milk') with DIFFERENT filters (1% vs 3%) + 'ml' target on 'g' category ('dairy_butter_cream') => 200!
        resp_ok = client.post(
            "/api/v1/basket/optimize",
            json={
                "location": {"lat": 32.0158, "lng": 34.7874, "radius_km": 5},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"attributes": {"fat_percent": 1}},
                        "client_item_id": "milk-1pct",
                    },
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_milk",
                        "target_amount": 1000,
                        "target_unit": "ml",
                        "filters": {"attributes": {"fat_percent": 3}},
                        "client_item_id": "milk-3pct",
                    },
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "dairy_butter_cream",
                        "target_amount": 500,
                        "target_unit": "ml",
                        "client_item_id": "cream-ml",
                    },
                ],
            },
        )
        assert resp_ok.status_code == 200
        body = resp_ok.json()
        assert body["best_single_store"] is not None
        assert body["best_single_store"]["covered_count"] == 3
        returned_client_ids = [it["client_item_id"] for it in body["best_single_store"]["items"]]
        assert returned_client_ids == ["milk-1pct", "milk-3pct", "cream-ml"]

    def test_c04_end_to_end_split_single_substitution_exclusions_promos_and_alternatives(
        self, isolated_test_db: str  # noqa: F811
    ) -> None:
        self._seed_m4_fixture_db(isolated_test_db)
        client = TestClient(app)

        # 5-item basket:
        # 0. EXACT 7290000066318 x2 (milk 3%, substituted in Store 102 by 7290000066325)
        # 1. CATEGORY dairy_milk 1% 1000ml
        # 2. CATEGORY pantry_pasta 1000g (ceil(1000/400) = 3 packs)
        # 3. CATEGORY dairy_butter_cream 500ml (ceil(500/250) = 2 packs; missing in Store 103)
        # 4. EXACT 7290000099002 x1 (unstocked everywhere => unpriced_items; 4/5 = 80% >= 70% eligible!)
        basket_items = [
            {
                "item_type": "EXACT_BARCODE",
                "barcode": "7290000066318",
                "quantity": 2,
                "allow_substitute": True,
                "client_item_id": "c-milk3",
            },
            {
                "item_type": "CATEGORY",
                "category_slug": "dairy_milk",
                "target_amount": 1000,
                "target_unit": "ml",
                "filters": {"attributes": {"fat_percent": 1}},
                "client_item_id": "c-milk1",
            },
            {
                "item_type": "CATEGORY",
                "category_slug": "pantry_pasta",
                "target_amount": 1000,
                "target_unit": "g",
                "client_item_id": "c-pasta",
            },
            {
                "item_type": "CATEGORY",
                "category_slug": "dairy_butter_cream",
                "target_amount": 500,
                "target_unit": "ml",
                "client_item_id": "c-cream",
            },
            {
                "item_type": "EXACT_BARCODE",
                "barcode": "7290000099002",
                "quantity": 1,
                "allow_substitute": False,
                "client_item_id": "c-unstocked",
            },
        ]

        # 1. Default penalty=0 => optimal same-set SPLIT is Store 102 (cream=12 NIS) + Store 103 (milk3%=8 + milk1%=4 + pasta=12 = 24 NIS)
        #    = 36.0 NIS covering the exact same 4 items as best single Store 102 (48.0 NIS) => gross_savings = net_savings = 12.0 NIS!
        resp = client.post(
            "/api/v1/basket/optimize",
            json={"location": {"lat": 32.0158, "lng": 34.7874, "radius_km": 5}, "items": basket_items},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["distance_type"] == "straight_line"
        assert data["travel_penalty_nis"] == 0.0
        assert data["recommendation"] == "SPLIT"
        assert data["gross_savings"] == 12.0
        assert data["net_savings"] == 12.0

        # Verify excluded stores 104 (null last_file_published_at) and 105 (inactive chain) never appear anywhere
        all_returned_store_ids: set[int] = set()
        if data["best_single_store"]:
            all_returned_store_ids.add(data["best_single_store"]["store_id"])
        if data["best_two_store_split"]:
            for leg in data["best_two_store_split"]["stores"]:
                all_returned_store_ids.add(leg["store_id"])
        for low_s in data["low_coverage_stores"]:
            all_returned_store_ids.add(low_s["store_id"])
        assert 104 not in all_returned_store_ids
        assert 105 not in all_returned_store_ids

        # Verify unpriced_items contains item 4
        assert len(data["unpriced_items"]) == 1
        assert data["unpriced_items"][0]["client_item_id"] == "c-unstocked"
        assert data["unpriced_items"][0]["barcode"] == "7290000099002"

        # Verify best_single_store is Store 102 (48.0 NIS, stale=True, substituted milk 3%, ceil pasta=3 packs, promo flags)
        single = data["best_single_store"]
        assert single["store_id"] == 102
        assert single["stale"] is True
        assert single["total"] == 48.0
        assert single["covered_count"] == 4
        assert single["is_partial_coverage"] is True
        assert single["missing_count"] == 1
        by_cid_single = {line["client_item_id"]: line for line in single["items"]}

        sub_line = by_cid_single["c-milk3"]
        assert sub_line["substituted"] is True
        assert sub_line["original_barcode"] == "7290000066318"
        assert sub_line["substitute_barcode"] == "7290000066325"
        assert sub_line["barcode"] == "7290000066325"
        assert sub_line["line_total"] == 14.0

        pasta_line = by_cid_single["c-pasta"]
        assert pasta_line["packs_to_buy"] == 3
        assert pasta_line["line_total"] == 15.0
        assert pasta_line["has_promo"] is False
        assert pasta_line["has_club_promo"] is True

        cream_line = by_cid_single["c-cream"]
        # Expired promo on (102, 7290000088006) MUST be excluded!
        assert cream_line["has_promo"] is False
        assert cream_line["has_club_promo"] is False

        # Verify optimal split legs: Store 102 (stale=True, cream=12.0) + Store 103 (stale=False, milk3%+milk1%+pasta=24.0) = 36.0
        split = data["best_two_store_split"]
        assert split["total"] == 36.0
        assert split["subtotal"] == 36.0
        assert split["stale"] is True
        leg_102 = next(l for l in split["stores"] if l["store_id"] == 102)
        leg_103 = next(l for l in split["stores"] if l["store_id"] == 103)
        assert leg_102["stale"] is True
        assert leg_102["subtotal"] == 12.0
        assert [it["client_item_id"] for it in leg_102["items"]] == ["c-cream"]
        assert leg_103["stale"] is False
        assert leg_103["subtotal"] == 24.0
        assert [it["client_item_id"] for it in leg_103["items"]] == ["c-milk3", "c-milk1", "c-pasta"]

        # 2. With travel_penalty_nis=15 (> 12.0 gross savings) => flips to SINGLE_STORE (net_savings = -3.0)
        resp_pen = client.post(
            "/api/v1/basket/optimize",
            json={
                "location": {"lat": 32.0158, "lng": 34.7874, "radius_km": 5},
                "constraints": {"travel_penalty_nis": 15},
                "items": basket_items,
            },
        )
        assert resp_pen.status_code == 200
        d_pen = resp_pen.json()
        assert d_pen["recommendation"] == "SINGLE_STORE"
        assert d_pen["gross_savings"] == 12.0
        assert d_pen["net_savings"] == -3.0
        assert d_pen["best_single_store"]["store_id"] == 102

        # 3. Store 103 covers 3/5 items (60% < 70%) so in the 5-item basket it goes to low_coverage_stores;
        #    Now test a 4-item basket (dropping c-unstocked) with CHAIN_B excluded and max_stores=1:
        #    Store 101 wins 4/4 (65.0 NIS, fresh, active general promo on milk3%),
        #    and Store 103 (3/4 = 75%, 24.0 NIS < 65.0 NIS) appears in partial_coverage_alternatives!
        resp_4 = client.post(
            "/api/v1/basket/optimize",
            json={
                "location": {"lat": 32.0158, "lng": 34.7874, "radius_km": 5},
                "constraints": {"max_stores": 1, "excluded_chain_ids": ["CHAIN_B"]},
                "items": basket_items[:4],
            },
        )
        assert resp_4.status_code == 200
        d4 = resp_4.json()
        assert d4["recommendation"] == "SINGLE_STORE"
        assert d4["best_single_store"]["store_id"] == 101
        assert d4["best_single_store"]["stale"] is False
        milk3_101 = next(it for it in d4["best_single_store"]["items"] if it["client_item_id"] == "c-milk3")
        assert milk3_101["has_promo"] is True
        assert milk3_101["has_club_promo"] is False
        assert len(d4["partial_coverage_alternatives"]) == 1
        alt_103 = d4["partial_coverage_alternatives"][0]
        assert alt_103["store_id"] == 103
        assert alt_103["is_partial_coverage"] is True
        assert alt_103["covered_count"] == 3
        assert alt_103["total"] == 24.0
        assert [m["client_item_id"] for m in alt_103["missing_items"]] == ["c-cream"]

    def test_c05_sql_ranking_exact_parity_with_suspect_mismatch_and_hebrew_text_filters(
        self, isolated_test_db: str  # noqa: F811
    ) -> None:
        self._seed_m4_fixture_db(isolated_test_db)
        now = dt.datetime.now(dt.timezone.utc)
        with psycopg.connect(isolated_test_db, autocommit=True) as conn:
            with conn.cursor() as cur:
                # Insert two suspect-ratio pasta products into Store 101:
                # 1) 7290000077017: cheap (2.00 NIS / 400g), price_ratio_suspect=True, DISCORDANT raw names (Jaccard < 0.35) => MUST BE EXCLUDED!
                # 2) 7290000077024: cheap (3.00 NIS / 400g), price_ratio_suspect=True, MATCHING raw names across chains => MUST WIN!
                cur.execute(
                    """
                    INSERT INTO products (
                      barcode, display_name, search_text, brand, category_slug,
                      normalized_amount, normalized_unit, pack_count,
                      size_source, size_conflict, price_ratio_suspect,
                      attributes, classification_status, classification_source
                    )
                    VALUES
                      ('7290000077017', 'פסטה חשודה 400 גרם', 'פסטה חשודה', 'אסם-פרימיום', 'pantry_pasta', 400, 'g', 1, 'XML_FIELDS', FALSE, TRUE, '{"diet_type": "טבעוני"}'::jsonb, 'DONE', 'DETERMINISTIC'),
                      ('7290000077024', 'פסטה תקינה במבצע 400 גרם', 'פסטה תקינה', 'אסם "פרימיום"', 'pantry_pasta', 400, 'g', 1, 'XML_FIELDS', FALSE, TRUE, '{"diet_type": "טבעוני!"}'::jsonb, 'DONE', 'DETERMINISTIC');
                    """
                )
                cur.execute(
                    """
                    INSERT INTO product_name_observations (chain_id, barcode, raw_name, last_seen_at)
                    VALUES
                      ('CHAIN_A', '7290000077017', 'פסטה ספגטי 400 גרם', %s),
                      ('CHAIN_B', '7290000077017', 'מארז 12 קופסאות רסק עגבניות', %s),
                      ('CHAIN_A', '7290000077024', 'פסטה פנה אסם פרימיום 400 גרם', %s),
                      ('CHAIN_B', '7290000077024', 'אסם פרימיום פסטה פנה 400 ג׳', %s);
                    """,
                    (now, now, now, now),
                )
                cur.execute(
                    """
                    INSERT INTO store_prices (store_id, barcode, price, price_updated_at, last_seen_at)
                    VALUES
                      (101, '7290000077017', 2.00, %s, %s),
                      (101, '7290000077024', 3.00, %s, %s);
                    """,
                    (now, now, now, now),
                )

        client = TestClient(app)
        # Filter by normalized Hebrew brand ('אסם פרימיום' matches 'אסם "פרימיום"') and diet_type ('טבעוני' matches 'טבעוני!');
        # discordant 7290000077017 (2.00 NIS) must be excluded, and matching-name 7290000077024 (3.00 NIS) must win!
        resp = client.post(
            "/api/v1/basket/optimize",
            json={
                "location": {"lat": 32.0158, "lng": 34.7874, "radius_km": 5},
                "constraints": {"max_stores": 1, "excluded_chain_ids": ["CHAIN_B", "CHAIN_C"]},
                "items": [
                    {
                        "item_type": "CATEGORY",
                        "category_slug": "pantry_pasta",
                        "target_amount": 1000,
                        "target_unit": "g",
                        "filters": {
                            "brands": ["אסם פרימיום"],
                            "attributes": {"diet_type": "טבעוני"},
                        },
                        "client_item_id": "pasta-filtered",
                    },
                    {
                        "item_type": "EXACT_BARCODE",
                        "barcode": "7290000077017",
                        "quantity": 1,
                        "client_item_id": "exact-suspect",
                    },
                ],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        lines = {it["client_item_id"]: it for it in body["best_single_store"]["items"]}
        assert lines["pasta-filtered"]["barcode"] == "7290000077024"
        assert lines["pasta-filtered"]["packs_to_buy"] == 3
        assert lines["pasta-filtered"]["line_total"] == 9.0
        assert lines["pasta-filtered"]["price_warning"] is False
        # Exact barcode request for 7290000077017 keeps its price (2.00) and sets price_warning=True
        assert lines["exact-suspect"]["barcode"] == "7290000077017"
        assert lines["exact-suspect"]["line_total"] == 2.0
        assert lines["exact-suspect"]["price_warning"] is True
