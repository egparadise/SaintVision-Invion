# First interactive account

After migration 0088 and separate control epoch setup, set INV_API_CONFIG to the
protected integrated server configuration and INV_PROVISION_DSN to the provisioning
owner connection. Use a superuser or BYPASSRLS role with the necessary grants
only for this operator command. Never use that connection for either application service. Use the identity provider exact issuer and subject, a new canonical
user ID and the configured tenant. Use a protected operator console without history
or command tracing. Do not copy arguments into tickets or logs.

Run tools/provision_account.py with --account-only, --tenant, --user, --issuer,
--sub and --check. Repeat with --apply and --reason in place of --check. Omit
--project and --grant. Without the explicit mode both remain mandatory. The tool
requires visibility of conflicting identities across tenants. It refuses a reused
subject under a different account or tenant. Neither an account nor its permissions
are overwritten. If operator authority is later granted, the account-only check
will refuse that subject without modifying the existing account. The audit discriminator is grant_scope. Only account-only has
a null project_id. Audit history blocks downgrade once this mode has been used.

A linked active account can create a project directly through POST /v1/projects.
No administrator permission or separate grant is needed. Creation adds owner
membership and request permission for this project only. Approval, node access
and storage budgets are separate. A configured private working root must pass
a durable storage probe for a new workspace to reach ready.
