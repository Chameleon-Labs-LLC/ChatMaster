"""Poll utilities including ranked choice vote tallying.

This module provides utilities for processing poll results,
including Instant Runoff Voting (IRV) for ranked choice polls.
"""

from typing import Dict, List, Optional, Any
from collections import defaultdict
import logging

log = logging.getLogger(__name__)


def tally_ranked_choice(votes: List[Dict[str, Any]], options: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Tally ranked choice votes using Instant Runoff Voting (IRV).

    Args:
        votes: List of vote records with 'voter_id', 'option_id', and 'rank'
        options: List of poll options with 'id' and 'option_text'

    Returns:
        Dictionary containing:
        - winner: The winning option dict or None if tie
        - rounds: List of round results showing elimination process
        - final_votes: Vote counts in final round
        - total_voters: Number of unique voters
    """
    if not votes or not options:
        return {
            "winner": None,
            "rounds": [],
            "final_votes": {},
            "total_voters": 0
        }

    # Build option lookup
    option_map = {opt["id"]: opt for opt in options}
    active_options = set(opt["id"] for opt in options)

    # Group votes by voter, ordered by rank
    voter_ballots = defaultdict(list)
    for vote in votes:
        voter_ballots[vote["voter_id"]].append({
            "option_id": vote["option_id"],
            "rank": vote["rank"] or 1
        })

    # Sort each ballot by rank
    for voter_id in voter_ballots:
        voter_ballots[voter_id].sort(key=lambda v: v["rank"])

    total_voters = len(voter_ballots)
    rounds = []

    while len(active_options) > 1:
        # Count first valid choice for each voter
        vote_counts = defaultdict(int)
        votes_for_option = defaultdict(list)  # Track which voters voted for each option

        for voter_id, ballot in voter_ballots.items():
            # Find first choice that's still active
            for choice in ballot:
                if choice["option_id"] in active_options:
                    vote_counts[choice["option_id"]] += 1
                    votes_for_option[choice["option_id"]].append(voter_id)
                    break

        # Calculate current standings
        round_result = {
            "round": len(rounds) + 1,
            "counts": {
                option_map[opt_id]["option_text"]: count
                for opt_id, count in vote_counts.items()
            },
            "active_options": len(active_options),
            "eliminated": None
        }

        # Check for majority winner
        total_counted = sum(vote_counts.values())
        for opt_id, count in vote_counts.items():
            if count > total_counted / 2:
                round_result["winner"] = option_map[opt_id]["option_text"]
                rounds.append(round_result)
                return {
                    "winner": option_map[opt_id],
                    "rounds": rounds,
                    "final_votes": {
                        option_map[oid]["option_text"]: cnt
                        for oid, cnt in vote_counts.items()
                    },
                    "total_voters": total_voters,
                    "winning_percentage": (count / total_counted * 100) if total_counted > 0 else 0
                }

        # No majority - eliminate option with fewest votes
        if not vote_counts:
            # No valid votes left
            break

        min_votes = min(vote_counts.values())
        eliminated = [
            opt_id for opt_id, count in vote_counts.items()
            if count == min_votes
        ]

        # If there's a tie for last place, eliminate the one that appears last alphabetically
        # (deterministic tiebreaker)
        if len(eliminated) > 1:
            eliminated.sort(key=lambda x: option_map[x]["option_text"])
            eliminated = [eliminated[-1]]  # Eliminate last alphabetically

        eliminated_id = eliminated[0]
        round_result["eliminated"] = option_map[eliminated_id]["option_text"]
        rounds.append(round_result)

        # Remove from active options
        active_options.remove(eliminated_id)

    # Final round - one option remaining or tie
    final_counts = {}
    for opt_id in active_options:
        count = sum(
            1 for ballot in voter_ballots.values()
            if any(c["option_id"] == opt_id and c["option_id"] in active_options for c in ballot)
        )
        final_counts[option_map[opt_id]["option_text"]] = count

    winner = None
    if len(active_options) == 1:
        winner_id = list(active_options)[0]
        winner = option_map[winner_id]

    return {
        "winner": winner,
        "rounds": rounds,
        "final_votes": final_counts,
        "total_voters": total_voters,
        "winning_percentage": 100.0 if winner else 0
    }


def format_ranked_results(results: Dict[str, Any]) -> str:
    """Format ranked choice results for display.

    Args:
        results: Output from tally_ranked_choice()

    Returns:
        Formatted string showing the IRV process
    """
    lines = []
    lines.append(f"**Ranked Choice Voting Results**")
    lines.append(f"Total voters: {results['total_voters']}")
    lines.append("")

    for round_data in results["rounds"]:
        lines.append(f"**Round {round_data['round']}:**")

        # Sort by votes descending
        sorted_counts = sorted(
            round_data["counts"].items(),
            key=lambda x: x[1],
            reverse=True
        )

        for option, count in sorted_counts:
            lines.append(f"  {option}: {count} votes")

        if round_data.get("winner"):
            lines.append(f"  ✓ **Winner: {round_data['winner']}** (majority reached)")
        elif round_data.get("eliminated"):
            lines.append(f"  ✗ Eliminated: {round_data['eliminated']}")

        lines.append("")

    if results["winner"]:
        pct = results.get("winning_percentage", 0)
        lines.append(f"🏆 **Winner: {results['winner']['option_text']}** ({pct:.1f}%)")
    else:
        lines.append("No clear winner (tie)")

    return "\n".join(lines)
