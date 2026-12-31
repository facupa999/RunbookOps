---
slug: pm-003-auth-jwks-rotation-outage
title: "PM-003: Postmortem — Auth Gateway 401 Storm After Scheduled Key Rotation"
doc_type: postmortem
service_name: auth-gateway
tags: [postmortem, auth-gateway, jwks, key-rotation, 401]
---

# PM-003: Auth Gateway 401 Storm After Scheduled Key Rotation

## Incident Summary
- **Severity:** SEV-1 (Duration: 14 minutes)
- **Impact:** 100% of newly issued access tokens were rejected with HTTP 401 (`KID_NOT_FOUND_IN_KEYSET`).

## Root Cause
The quarterly IdP signing key rotation published a new `kid` (`key-2026-q4`). Because `auth-gateway` caches the JWKS response in memory for 6 hours without reactive cache invalidation on unknown `kid`, existing pods continued validating tokens against the retired keyset.

## Resolution & Lessons Learned
- A rolling restart (`restart_service` with `rolling=true`) cleared the stale in-memory cache and restored auth traffic in under 2 minutes.
- **Key Lesson:** A `JWT_JWKS_STALE_KEY` / `KID_NOT_FOUND_IN_KEYSET` spike with no recent deploys should immediately trigger a rolling restart proposal, NOT a deployment rollback.
