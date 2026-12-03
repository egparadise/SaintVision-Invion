# 0071 O6 catalogue review

The four new SECURITY DEFINER entries are bound to migration source 0c20b6c3bc4f79f57c962ecb4c6fe41b284755de, SQL blob 0b521f90696bcc009d2e7b01093b828a4eaf4390. The policy records the SHA-256 of each PostgreSQL 16.9 installed definition, its exact non-owner EXECUTE grants and its owner. The earlier 17 signatures retain their prior review. [Previous catalogue decision](fleet5-20261105-root/first-workspace-ac11-catalogue-delta-r1/root-architecture-decision.md)

| Routine | Non-owner EXECUTE | Reviewed operation |
| --- | --- | --- |
| o6.capture | None | Always-enabled outbox triggers journal transitions and coverage invalidation. |
| o6.current_episode | inv_o6_command | Reads the current episode after checking the command login and tenant. |
| o6.dispose | inv_o6_command | Records an authenticated disposition, binds audit and episode identifiers, and updates the outbox in the same transaction. |
| o6.window_summary | inv_o6_reader | Returns tenant-scoped aggregate counts and checks continuous coverage through the inclusive end using the actual attached audit partition ranges. |

All four routines run as the NOLOGIN inv_o6_guard role. The seven O6 routines fix their search path to pg_catalog followed by pg_temp. The binding helper uses qualified catalogue relations and checks the session login name, role OID, purpose and tenant. Application and kernel roles have no O6 execution grant. The guard owns the four routines, has no schema CREATE privilege and cannot bypass forced row security.

The audit policy permits the guard to read event_id, occurred_at and tenant_id for linkage. The login receives the aggregate through the reader routine. The guard also holds table-wide INSERT on audit_events and SELECT/INSERT on idempotency_records. The audit policy accepts a bound login of either purpose. These are wider grants than the present bodies require. Acceptance applies to the pinned definitions, owner and grants. Any change to the reader that permits writing needs a new review.

The existing RLS collector exercises a tenant GUC under switched roles. O6 authorization uses the original session login and a purpose-specific database binding. Extending that collector's owner-verified key exception would not measure this boundary. The O6 login checks and the audit column privilege ratchet provide its separate evidence. Provisioning, operational O6 and release acceptance remain open.

The corrected window_summary fixes UTC and ISO YMD for interpreting the catalogue bounds. Its installed PostgreSQL 16.9 definition has SHA-256 12cef1440adc743fc17739dac6ad04afe112b8875206bf770c2bf188db2f495f. The other six O6 definitions, the four definer owners and their grants matched the earlier review. The restore instructions at db510813 record the earlier e3a8535c SQL and its restore measurements. Their historical digests apply to that source.
