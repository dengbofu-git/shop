"""Remove application-only ownership/provenance metadata from model inputs."""

PRIVATE_CONTEXT_FIELDS = frozenset({
    'context_turn_id', 'budget_scope_evidence', 'task_id', 'task_revision', 'recommendation_task_id',
})


def model_context(value):
    if isinstance(value, dict):
        return {key: model_context(item) for key, item in value.items() if key not in PRIVATE_CONTEXT_FIELDS}
    if isinstance(value, list):
        return [model_context(item) for item in value]
    return value
