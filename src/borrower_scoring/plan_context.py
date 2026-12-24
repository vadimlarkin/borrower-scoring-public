"""Semantic participant comparison without changing the approved plan or its hash."""
from copy import deepcopy
import json

# Contract collections describe sets. Other fields keep their original meaning.
PARTICIPANT_SETS = frozenset({'roles', 'previous_names', 'regions', 'courts',
                              'urls', 'phones', 'source_refs'})


def participant_context(participant):
    if participant is None:
        return None
    result = deepcopy(participant)
    for key in PARTICIPANT_SETS:
        if isinstance(result.get(key), list):
            keyed = {json.dumps(value, ensure_ascii=False, sort_keys=True): value
                     for value in result[key]}
            result[key] = [keyed[identity] for identity in sorted(keyed)]
    return result
