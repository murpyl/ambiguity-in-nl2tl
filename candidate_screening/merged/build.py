"""Build the mechanism-deduplicated ambiguous dataset from the frozen merge."""

import json
import tarfile
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
OLD = "candidate_screening/merged"

# Each line names the retained sample and the ambiguity it represents.
DISTINCTIONS = {
    "joint_separate_012": "Must two recurring event patterns share their occurrence steps?",
    "negated_witness_condition_002": "Must neither condition hold, or is the conjunction forbidden?",
    "next_later_006": "How soon after the trigger must the response begin?",
    "or_scope_002": "May both of the two alternative responses occur?",
    "order_scope_004": "Must one trigger have the sequence of responses, or must every trigger have it?",
    "until_termination_004": "Does the maintenance obligation require the release eventually to occur?",
    "persistent_choice_001": "Must the same resource satisfy the obligation throughout its scope?",
    "synchronized_occurrence_001": "Does synchronization demand an occurrence, universal coincidence, or both?",
    "relative_response_anchor_002": "Is the response delay measured from the checkpoint or the later trigger?",
    "final_event_pair_002": "Does the timing modifier govern both actions or only the last one?",
    "compound_trigger_grouping_004": "Does the enabling condition qualify one trigger alternative or both?",
    "exception_scope_004": "Does an exception excuse both actions or only one?",
    "deadline_existence_001": "Does an unclosed interval still owe the required event?",
    "overlapping_occurrences_001": "May two counted occurrences share a step?",
    "response_occurrence_003": "Must the first candidate event qualify, or can a later one qualify?",
    "exact_window_cardinality_001": "Does exactly one count all candidate events or only qualifying ones?",
    "exception_sampling_time_001": "Is the waiver sampled when the obligation starts or at the deadline?",
    "invalidated_precedence_001": "Can a past authorization be reused after it has justified one action?",
    "windowed_alternation_002": "May the alternating sequence end with an unmatched opening event?",
    "retrospective_selection_001": "Does middle select the chronological midpoint or the median value?",
    "rollback_snapshot_001": "Which bit does undo restore when a flip and a checkpoint coincided?",
    "sampled_threshold_001": "Does maintenance mask the warning or also remove observations from the count?",
    "sampled_grant_001": "Does the capture step itself count toward the subsequent transfer quota?",
    "convergent_disagreement_001": "Does the report see pre-update or post-update channel memories once errors must cease?",
    "shared_handover_001": "Which format owns the one checkpoint at which both logs switch?",
}

FAMILY_REP = {
    "joint_separate": "joint_separate_012", "windowed_coordination": "joint_separate_012",
    "recurring_run_alignment": "joint_separate_012",
    "negation_scope": "negated_witness_condition_002", "negated_witness_condition": "negated_witness_condition_002",
    "same_later": "next_later_006", "next_later": "next_later_006",
    "order_scope": "order_scope_004", "or_scope": "or_scope_002",
    "until_termination": "until_termination_004", "termination_commitment": "until_termination_004",
    "persistent_choice": "persistent_choice_001", "synchronized_occurrence": "synchronized_occurrence_001",
    "relative_response_anchor": "relative_response_anchor_002", "final_event_pair": "final_event_pair_002",
    "temporal_modifier_attachment": "final_event_pair_002", "compound_trigger_grouping": "compound_trigger_grouping_004",
    "exception_scope": "exception_scope_004", "deadline_existence": "deadline_existence_001",
    "overlapping_occurrences": "overlapping_occurrences_001", "response_occurrence": "response_occurrence_003",
    "exact_window_cardinality": "exact_window_cardinality_001", "exception_sampling_time": "exception_sampling_time_001",
    "invalidated_precedence": "invalidated_precedence_001", "windowed_alternation": "windowed_alternation_002",
    "latched_disagreement": "convergent_disagreement_001",
}
# Some old labels describe the surface topic rather than the competing golds.
OVERRIDES = {
    "joint_separate_008": "until_termination_004", "or_scope_003": "next_later_006",
    "or_scope_005": "persistent_choice_001", "or_scope_006": "persistent_choice_001",
    "final_event_pair_001": "persistent_choice_001",
}


def main():
    with tarfile.open(HERE / "history.tar.xz", "r:xz") as history:
        rows = json.load(history.extractfile(f"{OLD}/dataset.json"))
        old_links = json.load(history.extractfile(f"{OLD}/provenance.json"))["sources"]
    members = defaultdict(list)
    for row in rows.values():
        if row["kind"] == "ambiguous":
            pid = row["pair_id"]
            rep = OVERRIDES.get(pid, FAMILY_REP.get(row["family_id"], pid))
            members[rep].append(pid)
    assert set(members) == set(DISTINCTIONS)
    assert all(rep in group for rep, group in members.items())
    output = {f"{rep}:ambiguous": rows[f"{rep}:ambiguous"] for rep in DISTINCTIONS}
    controls = defaultdict(dict)
    for link in old_links:
        if "parent_reading_index" not in link or link["parent"] not in members:
            continue
        index = link["parent_reading_index"]
        reference = dict(archived_row=link["canonical"],
                         control_to_parent_atoms=link["canonical_control_to_parent_atoms"])
        controls[link["parent"]].setdefault(index, reference)
    audit = {
        rep: dict(distinction=text, removed=sorted(set(members[rep]) - {rep}),
                  archived_controls=controls[rep])
        for rep, text in DISTINCTIONS.items()
    }
    for path, data in [("dataset.json", output), ("provenance.json", audit)]:
        (HERE / path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    print(f"{sum(map(len, members.values()))} ambiguous candidates -> {len(output)} representatives")


if __name__ == "__main__":
    main()
