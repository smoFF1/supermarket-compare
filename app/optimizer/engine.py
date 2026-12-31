from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np

INT64_MAX = np.int64(np.iinfo(np.int64).max)

RecommendationType = Literal["SINGLE_STORE", "SPLIT", "SPLIT_FOR_COVERAGE", "NO_VALID_STORE"]


@dataclass(frozen=True, slots=True)
class SingleStorePlan:
    store_index: int
    store_id: int
    chain_id: str
    distance_km: float
    covered_count: int
    total_items: int
    subtotal_agorot: int
    total_agorot: int
    covered_item_indices: tuple[int, ...]
    missing_item_indices: tuple[int, ...]
    is_partial_coverage: bool


@dataclass(frozen=True, slots=True)
class TwoStorePlan:
    store_1_index: int
    store_2_index: int
    store_1_id: int
    store_2_id: int
    store_1_chain_id: str
    store_2_chain_id: str
    store_1_distance_km: float
    store_2_distance_km: float
    store_1_subtotal_agorot: int
    store_2_subtotal_agorot: int
    store_1_item_indices: tuple[int, ...]
    store_2_item_indices: tuple[int, ...]
    covered_count: int
    total_items: int
    subtotal_agorot: int
    travel_penalty_agorot: int
    total_agorot: int
    covered_item_indices: tuple[int, ...]
    missing_item_indices: tuple[int, ...]
    is_partial_coverage: bool


@dataclass(frozen=True, slots=True)
class EngineResult:
    recommendation: RecommendationType
    total_items: int
    travel_penalty_agorot: int
    gross_savings_agorot: int | None
    net_savings_agorot: int | None
    best_single_store: SingleStorePlan | None
    best_two_store_split: TwoStorePlan | None
    partial_coverage_alternatives: tuple[SingleStorePlan | TwoStorePlan, ...]
    low_coverage_stores: tuple[SingleStorePlan, ...]
    unpriced_item_indices: tuple[int, ...]


def _build_single_plan(
    *,
    orig_store_idx: int,
    store_id: int,
    chain_id: str,
    distance_km: float,
    covered_count: int,
    total_items: int,
    subtotal_agorot: int,
    row_valid_mask: np.ndarray,
) -> SingleStorePlan:
    covered_idx = tuple(int(x) for x in np.flatnonzero(row_valid_mask))
    missing_idx = tuple(int(x) for x in np.flatnonzero(~row_valid_mask))
    return SingleStorePlan(
        store_index=orig_store_idx,
        store_id=store_id,
        chain_id=chain_id,
        distance_km=distance_km,
        covered_count=covered_count,
        total_items=total_items,
        subtotal_agorot=subtotal_agorot,
        total_agorot=subtotal_agorot,
        covered_item_indices=covered_idx,
        missing_item_indices=missing_idx,
        is_partial_coverage=covered_count < total_items,
    )


def optimize_matrix(
    *,
    cost_agorot: np.ndarray,
    valid_mask: np.ndarray,
    store_ids: Sequence[int] | np.ndarray,
    distances_km: Sequence[float] | np.ndarray,
    chain_ids: Sequence[str],
    max_stores: int = 2,
    travel_penalty_agorot: int = 0,
    missing_policy: Literal["SUBSTITUTE", "STRICT"] = "SUBSTITUTE",
) -> EngineResult:
    """Pure NumPy int64 basket optimizer (zero DB dependencies, zero float money math)."""
    costs_in = np.asarray(cost_agorot, dtype=np.int64)
    mask_in = np.asarray(valid_mask, dtype=np.bool_)
    if costs_in.ndim != 2 or mask_in.ndim != 2 or costs_in.shape != mask_in.shape:
        raise ValueError("cost_agorot and valid_mask must be 2D arrays with identical shape (S, I)")

    num_stores, num_items = costs_in.shape
    if num_items < 1:
        raise ValueError("Basket must contain at least 1 item")
    if len(store_ids) != num_stores or len(distances_km) != num_stores or len(chain_ids) != num_stores:
        raise ValueError("store_ids, distances_km, and chain_ids must have length S")
    if max_stores not in (1, 2):
        raise ValueError("max_stores must be 1 or 2")
    if travel_penalty_agorot < 0:
        raise ValueError("travel_penalty_agorot must be >= 0")

    penalty_i64 = np.int64(int(travel_penalty_agorot))

    if num_stores == 0:
        return EngineResult(
            recommendation="NO_VALID_STORE",
            total_items=num_items,
            travel_penalty_agorot=int(penalty_i64),
            gross_savings_agorot=None,
            net_savings_agorot=None,
            best_single_store=None,
            best_two_store_split=None,
            partial_coverage_alternatives=(),
            low_coverage_stores=(),
            unpriced_item_indices=tuple(range(num_items)),
        )

    store_ids_in = np.asarray(store_ids, dtype=np.int64)
    distances_in = np.asarray(distances_km, dtype=np.float64)

    # Pre-order stores by (distance_km ASC, store_id ASC).
    # For any pair (i, j) with i < j, store i is strictly preferred on exact agorot price ties.
    order = np.lexsort((store_ids_in, distances_in))
    costs = costs_in[order]
    mask = mask_in[order]
    s_ids = store_ids_in[order]
    s_dists = distances_in[order]
    s_chains = [str(chain_ids[int(k)]) for k in order]

    unpriced_indices = tuple(int(x) for x in np.flatnonzero(~np.any(mask, axis=0)))

    # 1. Single-store evaluation
    single_covered = mask.sum(axis=1, dtype=np.int64)
    safe_single_costs = np.where(mask, costs, np.int64(0))
    single_totals = safe_single_costs.sum(axis=1, dtype=np.int64)

    if missing_policy == "STRICT":
        single_elig_mask = single_covered == num_items
    else:
        single_elig_mask = (single_covered * 100) >= (70 * num_items)

    elig_single_pos = np.flatnonzero(single_elig_mask)
    inelig_single_pos = np.flatnonzero(~single_elig_mask)

    if elig_single_pos.size > 0:
        es_order = np.lexsort(
            (
                s_ids[elig_single_pos],
                s_dists[elig_single_pos],
                single_totals[elig_single_pos],
                -single_covered[elig_single_pos],
            )
        )
        sorted_elig_singles = elig_single_pos[es_order]
    else:
        sorted_elig_singles = elig_single_pos

    if inelig_single_pos.size > 0:
        ls_order = np.lexsort(
            (
                s_ids[inelig_single_pos],
                s_dists[inelig_single_pos],
                single_totals[inelig_single_pos],
                -single_covered[inelig_single_pos],
            )
        )
        sorted_low_singles = inelig_single_pos[ls_order]
    else:
        sorted_low_singles = inelig_single_pos

    low_coverage_plans = tuple(
        _build_single_plan(
            orig_store_idx=int(order[pos]),
            store_id=int(s_ids[pos]),
            chain_id=s_chains[int(pos)],
            distance_km=float(s_dists[pos]),
            covered_count=int(single_covered[pos]),
            total_items=num_items,
            subtotal_agorot=int(single_totals[pos]),
            row_valid_mask=mask[pos],
        )
        for pos in sorted_low_singles
    )

    best_single_plan: SingleStorePlan | None = None
    best_single_sorted_pos: int | None = None
    if sorted_elig_singles.size > 0:
        bs_pos = int(sorted_elig_singles[0])
        best_single_sorted_pos = bs_pos
        best_single_plan = _build_single_plan(
            orig_store_idx=int(order[bs_pos]),
            store_id=int(s_ids[bs_pos]),
            chain_id=s_chains[bs_pos],
            distance_km=float(s_dists[bs_pos]),
            covered_count=int(single_covered[bs_pos]),
            total_items=num_items,
            subtotal_agorot=int(single_totals[bs_pos]),
            row_valid_mask=mask[bs_pos],
        )

    # 2. Two-store pair evaluation (exact vectorized enumeration)
    has_pairs = max_stores == 2 and num_stores >= 2
    vp_i = np.empty(0, dtype=np.int64)
    vp_j = np.empty(0, dtype=np.int64)
    vp_valid = np.empty((0, num_items), dtype=np.bool_)
    vp_assign1 = np.empty((0, num_items), dtype=np.bool_)
    vp_assign2 = np.empty((0, num_items), dtype=np.bool_)
    vp_covered = np.empty(0, dtype=np.int64)
    vp_subtotals = np.empty(0, dtype=np.int64)
    vp_totals = np.empty(0, dtype=np.int64)
    vp_dist_sums = np.empty(0, dtype=np.float64)
    vp_min_ids = np.empty(0, dtype=np.int64)
    vp_max_ids = np.empty(0, dtype=np.int64)

    if has_pairs:
        p_i, p_j = np.triu_indices(num_stores, k=1)
        v1 = mask[p_i]
        v2 = mask[p_j]
        pair_valid = v1 | v2
        pair_covered = pair_valid.sum(axis=1, dtype=np.int64)

        if missing_policy == "STRICT":
            pair_elig_mask = pair_covered == num_items
        else:
            pair_elig_mask = (pair_covered * 100) >= (70 * num_items)

        ep_idx = np.flatnonzero(pair_elig_mask)
        if ep_idx.size > 0:
            ei = p_i[ep_idx]
            ej = p_j[ep_idx]
            ev1 = v1[ep_idx]
            ev2 = v2[ep_idx]
            ep_valid = pair_valid[ep_idx]
            ec1 = np.where(ev1, costs[ei], INT64_MAX)
            ec2 = np.where(ev2, costs[ej], INT64_MAX)

            # Because ei < ej in pre-ordered stores, ei has smaller (distance_km, store_id)
            assign1 = ep_valid & (ec1 <= ec2)
            assign2 = ep_valid & (ec2 < ec1)
            non_empty = (assign1.sum(axis=1) >= 1) & (assign2.sum(axis=1) >= 1)

            ne_idx = np.flatnonzero(non_empty)
            if ne_idx.size > 0:
                vi = ei[ne_idx]
                vj = ej[ne_idx]
                v_pair_valid = ep_valid[ne_idx]
                v_assign1 = assign1[ne_idx]
                v_assign2 = assign2[ne_idx]
                v_covered = pair_covered[ep_idx[ne_idx]]
                v_min_costs = np.where(v_pair_valid, np.minimum(ec1[ne_idx], ec2[ne_idx]), np.int64(0))
                v_subtotals = v_min_costs.sum(axis=1, dtype=np.int64)
                v_totals = v_subtotals + penalty_i64
                v_dist_sums = np.round(s_dists[vi] + s_dists[vj], 6)
                v_min_ids = np.minimum(s_ids[vi], s_ids[vj])
                v_max_ids = np.maximum(s_ids[vi], s_ids[vj])

                p_order = np.lexsort(
                    (
                        v_max_ids,
                        v_min_ids,
                        v_dist_sums,
                        v_totals,
                        -v_covered,
                    )
                )
                vp_i = vi[p_order]
                vp_j = vj[p_order]
                vp_valid = v_pair_valid[p_order]
                vp_assign1 = v_assign1[p_order]
                vp_assign2 = v_assign2[p_order]
                vp_covered = v_covered[p_order]
                vp_subtotals = v_subtotals[p_order]
                vp_totals = v_totals[p_order]
                vp_dist_sums = v_dist_sums[p_order]
                vp_min_ids = v_min_ids[p_order]
                vp_max_ids = v_max_ids[p_order]

    def _materialize_pair(pair_rank_idx: int) -> TwoStorePlan:
        si = int(vp_i[pair_rank_idx])
        sj = int(vp_j[pair_rank_idx])
        a1_mask = vp_assign1[pair_rank_idx]
        a2_mask = vp_assign2[pair_rank_idx]
        pv_mask = vp_valid[pair_rank_idx]
        s1_sub = int(np.where(a1_mask, costs[si], np.int64(0)).sum(dtype=np.int64))
        s2_sub = int(np.where(a2_mask, costs[sj], np.int64(0)).sum(dtype=np.int64))
        cov_cnt = int(vp_covered[pair_rank_idx])
        return TwoStorePlan(
            store_1_index=int(order[si]),
            store_2_index=int(order[sj]),
            store_1_id=int(s_ids[si]),
            store_2_id=int(s_ids[sj]),
            store_1_chain_id=s_chains[si],
            store_2_chain_id=s_chains[sj],
            store_1_distance_km=float(s_dists[si]),
            store_2_distance_km=float(s_dists[sj]),
            store_1_subtotal_agorot=s1_sub,
            store_2_subtotal_agorot=s2_sub,
            store_1_item_indices=tuple(int(x) for x in np.flatnonzero(a1_mask)),
            store_2_item_indices=tuple(int(x) for x in np.flatnonzero(a2_mask)),
            covered_count=cov_cnt,
            total_items=num_items,
            subtotal_agorot=int(vp_subtotals[pair_rank_idx]),
            travel_penalty_agorot=int(penalty_i64),
            total_agorot=int(vp_totals[pair_rank_idx]),
            covered_item_indices=tuple(int(x) for x in np.flatnonzero(pv_mask)),
            missing_item_indices=tuple(int(x) for x in np.flatnonzero(~pv_mask)),
            is_partial_coverage=cov_cnt < num_items,
        )

    best_overall_pair: TwoStorePlan | None = _materialize_pair(0) if vp_i.size > 0 else None

    best_same_set_pair: TwoStorePlan | None = None
    if best_single_plan is not None and best_single_sorted_pos is not None and vp_i.size > 0:
        single_mask_vec = mask[best_single_sorted_pos]
        same_cov_idx = np.flatnonzero(vp_covered == best_single_plan.covered_count)
        if same_cov_idx.size > 0:
            exact_same_rel = np.flatnonzero(np.all(vp_valid[same_cov_idx] == single_mask_vec, axis=1))
            if exact_same_rel.size > 0:
                best_same_set_pair = _materialize_pair(int(same_cov_idx[int(exact_same_rel[0])]))

    # 3. Recommendation & savings resolution
    recommendation: RecommendationType
    chosen_split: TwoStorePlan | None = None
    gross_savings_agorot: int | None = None
    net_savings_agorot: int | None = None

    if best_single_plan is None and best_overall_pair is None:
        recommendation = "NO_VALID_STORE"
    elif best_overall_pair is not None and (
        best_single_plan is None or best_overall_pair.covered_count > best_single_plan.covered_count
    ):
        recommendation = "SPLIT_FOR_COVERAGE"
        chosen_split = best_overall_pair
    else:
        assert best_single_plan is not None
        if best_same_set_pair is not None:
            chosen_split = best_same_set_pair
            gross_diff = best_single_plan.subtotal_agorot - best_same_set_pair.subtotal_agorot
            net_diff = best_single_plan.total_agorot - best_same_set_pair.total_agorot
            gross_savings_agorot = int(gross_diff)
            net_savings_agorot = int(net_diff)
            recommendation = "SPLIT" if net_diff > 0 else "SINGLE_STORE"
        else:
            recommendation = "SINGLE_STORE"
            chosen_split = best_overall_pair

    # 4. Partial-coverage cheaper alternatives (up to top 3, at most one per chain / chain-pair)
    winner_covered: int | None = None
    winner_total_agorot: int | None = None
    if recommendation == "SINGLE_STORE" and best_single_plan is not None:
        winner_covered = best_single_plan.covered_count
        winner_total_agorot = best_single_plan.total_agorot
    elif recommendation in ("SPLIT", "SPLIT_FOR_COVERAGE") and chosen_split is not None:
        winner_covered = chosen_split.covered_count
        winner_total_agorot = chosen_split.total_agorot

    alternatives: list[SingleStorePlan | TwoStorePlan] = []
    if winner_covered is not None and winner_total_agorot is not None:
        # Candidate tuple: (sort_key, chain_set_key, materialize_callable)
        alt_candidates: list[
            tuple[tuple[int, int, int, float, tuple[int, ...]], frozenset[str], SingleStorePlan | TwoStorePlan]
        ] = []

        seen_single_chains: set[frozenset[str]] = set()
        for pos_val in sorted_elig_singles:
            pos = int(pos_val)
            cov = int(single_covered[pos])
            tot = int(single_totals[pos])
            if cov < winner_covered and tot < winner_total_agorot:
                ckey = frozenset({s_chains[pos]})
                if ckey in seen_single_chains:
                    continue
                seen_single_chains.add(ckey)
                plan = _build_single_plan(
                    orig_store_idx=int(order[pos]),
                    store_id=int(s_ids[pos]),
                    chain_id=s_chains[pos],
                    distance_km=float(s_dists[pos]),
                    covered_count=cov,
                    total_items=num_items,
                    subtotal_agorot=tot,
                    row_valid_mask=mask[pos],
                )
                sort_key = (-cov, tot, 1, round(float(s_dists[pos]), 6), (int(s_ids[pos]),))
                alt_candidates.append((sort_key, ckey, plan))

        if vp_i.size > 0:
            alt_pair_mask = (vp_covered < winner_covered) & (vp_totals < winner_total_agorot)
            alt_pair_indices = np.flatnonzero(alt_pair_mask)
            seen_pair_chains: set[frozenset[str]] = set()
            for pr_idx_val in alt_pair_indices:
                pr_idx = int(pr_idx_val)
                si = int(vp_i[pr_idx])
                sj = int(vp_j[pr_idx])
                ckey = frozenset({s_chains[si], s_chains[sj]})
                if ckey in seen_pair_chains:
                    continue
                seen_pair_chains.add(ckey)
                p_plan = _materialize_pair(pr_idx)
                cov = int(vp_covered[pr_idx])
                tot = int(vp_totals[pr_idx])
                sort_key = (
                    -cov,
                    tot,
                    2,
                    float(vp_dist_sums[pr_idx]),
                    (int(vp_min_ids[pr_idx]), int(vp_max_ids[pr_idx])),
                )
                alt_candidates.append((sort_key, ckey, p_plan))
                if len(seen_pair_chains) >= 12:
                    break

        alt_candidates.sort(key=lambda entry: entry[0])
        used_chain_sets: set[frozenset[str]] = set()
        for _, ckey, plan_obj in alt_candidates:
            if ckey in used_chain_sets:
                continue
            used_chain_sets.add(ckey)
            alternatives.append(plan_obj)
            if len(alternatives) == 3:
                break

    return EngineResult(
        recommendation=recommendation,
        total_items=num_items,
        travel_penalty_agorot=int(penalty_i64),
        gross_savings_agorot=gross_savings_agorot,
        net_savings_agorot=net_savings_agorot,
        best_single_store=best_single_plan,
        best_two_store_split=chosen_split,
        partial_coverage_alternatives=tuple(alternatives),
        low_coverage_stores=low_coverage_plans,
        unpriced_item_indices=unpriced_indices,
    )
