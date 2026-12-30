# Issuance guard evidence

The CLI regression tests are in tests/test_offline_issuance_commands.py. Each
denial checks its guard's diagnostic and absence of a newly issued output.
Threshold tests assert the specific role, severity and exit status. The
lifetime test also measures the resulting DER certificate through the normal
issuance command. Mutation detection rate is unverified and reserved for
independent review.

| Review guard | Test name and parameter |
|---|---|
| Issuer CSR approval hash | test_sign_issuer_denies[request-pin] |
| Root approval pin | test_sign_issuer_denies[root-pin] |
| Root custody mismatch | test_sign_issuer_denies[custody] |
| Issuer path length zero | test_prepare_leaf_denies[pathlen] |
| CRL signing permission | test_sign_issuer_denies[crl] |
| CA 365-day cap | test_sign_issuer_denies[ca-days] |
| Plan approval hash | test_prepare_leaf_denies[plan-hash] |
| Historical pin and continuity together | test_prepare_leaf_denies[both], one substituted historical certificate |
| Historical pin alone | test_prepare_leaf_denies[old-pin] |
| Key continuity alone | test_prepare_leaf_denies[continuity] |
| Chain approval hash | test_prepare_leaf_denies[chain-pin] |
| Reservation approval hash | test_prepare_leaf_denies[reservations] |
| Reservation CSR binding | test_prepare_leaf_denies[csr] |
| Reservation SPKI binding | test_prepare_leaf_denies[spki] |
| Reservation collision | test_prepare_leaf_denies[duplicate] |
| Issuer key match | test_prepare_leaf_denies[issuer-key] |
| Issuer inside root validity | test_prepare_leaf_denies[issuer-containment] |
| Six-day leaf cap | test_prepare_leaf_denies[lifetime] and test_leaf_duration_including_backdate |
| Alarm pin binding | test_expiry_denies[pin] |
| Alarm URI binding | test_expiry_denies[uri] |
| Complete fleet | test_expiry_denies[missing] |
| Leaf thresholds | test_expiry_threshold[leaf] warning and critical |
| CA thresholds | test_expiry_threshold[CA] warning and critical |
| Policy thresholds | test_expiry_threshold[policy] warning and critical |
| Node-side CP identity | test_isolated_client_identity_refusal, loopback rehearsal command |


### Additional command-level negative cases

Each row names the pytest case in test_offline_issuance_commands.py. Each input
has one incorrect condition. The command must identify that condition and
leave the issuance output absent. Mutation detection is pending independent review.

| Guard | Command test |
|---|---|
| Detached operator signature | test_independent_grant_at_command[signature] |
| Grant expiration | test_independent_grant_at_command[expires] |
| Action-specific bindings | test_independent_grant_at_command[bindings] |
| Authorized operation | test_independent_grant_at_command[action] |
| Canonical approval reference | test_independent_grant_at_command[reference] |
| Out-of-band operator pin | test_independent_grant_at_command[pin] |
| Protected trust path owner | test_command_rejects_nonroot_trust_file |
| Issuer signing role pins | test_independent_grant_at_command[issuer-role] |
| Leaf issuance authority SPKI | test_independent_grant_at_command[leaf-authority] |
| New key generation grant | test_generation_binds_new_directory |
| Grant purpose | test_independent_grant_at_command[purpose] |
| Alert inventory chain pin | test_expiry_rejects_bad_authority_or_policy[chain] |
| Alert CA profile | test_expiry_rejects_bad_authority_or_policy[profile] |
| Policy bounded by leaf expiry | test_expiry_rejects_bad_authority_or_policy[policy-end] |
