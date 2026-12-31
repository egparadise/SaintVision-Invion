# Hosted CI image inputs

The PostgreSQL service in `.github/workflows/ac11-security-scan.yml` uses
`postgres:16` without a digest. The AC-11 evidence policy requires the reviewed
Git blob `2d933a6276fed023da3e652aeb794f0976c2b19c`. Only this exact file at this
path qualifies for the service exception in `tests/core/test_ci_images.py`.
Any byte change fails the check. Pin this service and remove the exception together
when the workflow is formally reviewed again. The existing approval list is unchanged.

The other 31 PostgreSQL services use the locked PostgreSQL 16 digest.
GitHub starts services before checkout, so these initial pulls cannot use
`tools/ci_images.py`. A registry outage can still prevent a job from starting.
The separate desktop browser workflow remains under its original approval.
