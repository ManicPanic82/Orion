# Remediation Summary

## Priority 1: Fix False Execution Success

**Status**: COMPLETE

**File**: `src/orion/capabilities/executor.py`

**Problem**: When `capability.handler is None`, the `CapabilityExecutor.execute()` method recorded "succeeded" and returned `{"success": True, "output": {"echo": step_input}, "error": None}`. This allowed any capability without an executable implementation to fabricate successful execution output — a critical security defect for HIGH-risk capabilities like `automation.execute`.

**Fix**: Changed the `handler is None` branch to return an honest failure:
- Records "failed" with error code "handler_unavailable" in the audit
- Returns `{"success": False, "error": "capability handler not configured", "error_code": "handler_unavailable"}`

**Rationale**: Consistent with Orion's fail-closed philosophy. A capability with no implementation must not report success.

**Verification**: All 846 tests pass. Ruff passes.

---

## Priority 2: Planner Fallback and Provider Truthfulness

**Status**: VERIFIED — No changes needed. Existing logic is correct.

**Files**: `src/orion/core/services.py:307-323` (pre-existing working-tree modifications)

**Verification**: All 846 tests pass, including `test_external_ollama_configuration_composes_shared_real_host` which confirms EXTERNAL Ollama mode correctly composes `ModelPlanner`.

**Key points**:
- `MockModelHost.is_mock = True` → `MockPlanner()` used directly
- `OpenAICompatibleLocalModelHost.is_mock = False` → `ModelPlanner()` attempted
- `PlannerUnavailableError` fallback to `MockPlanner` when host is genuinely unavailable
- `mock_flags()` and `snapshot_payload()` accurately report planner/model mock status

---

## Pre-existing Working-Tree Modifications (Preserved)

All original modifications from the prior session are preserved unchanged:

1. **`src/orion/core/services.py`**: 
   - Model host composition for EXTERNAL mode (Ollama/LM Studio)
   - Planner composition with `is_mock` check
   - Import of `MockModelHost` alongside `ModelHost`

2. **`tests/unit/test_core_service.py`**:
   - `test_core_started_event_reports_the_composed_model_and_planner` uses `tmp_path` for test isolation

---

## Test Results

```
846 passed in 131.73s (0:02:11)
Ruff: All checks passed
```

---

## Security Confirmation

- ✅ No handler means no false success
- ✅ No approval is bypassed
- ✅ No successful execution audit record for non-executed operations
- ✅ Caller receives honest, structured failure
- ✅ Existing legitimate mock behavior remains identifiable as mock
- ✅ High-risk automation remains fail-closed
- ✅ Mock/model status accurately reported through `mock_flags()` and `snapshot_payload()`