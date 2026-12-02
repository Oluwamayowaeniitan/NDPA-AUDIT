# NDPA-AUDIT

NDPA Audit Management Portal for Technical Audit and NDPC Compliance Audit Returns.

## Customer deployment

For a clean Ubuntu deployment using the single `ndpa-audit.service` unit, follow
[`docs/SINGLE_SERVICE.md`](docs/SINGLE_SERVICE.md).

The service supervises the web application and the internal reminder worker.
Do not install separate NDPA reminder `.service` or `.timer` units.

The first successful administrator login opens the dashboard and prompts for the
built-in administrator's email. That value is saved to the existing Users profile
email field and used for trial registration and subsequent paid-license requests.

Deploy and test changes from the `develop` branch first. Merge to `main` only after
a clean-server deployment and acceptance testing have passed.
