# QR Attendance System — DevOps

## 1. Overview

The QR Attendance System uses DevOps practices to improve software quality, automate validation, and support reliable application delivery.

## 2. DevOps Tools

| Tool | Purpose |
|---|---|
| Git | Source code version control |
| GitHub | Repository management |
| GitHub Actions | Continuous integration and release workflows |
| Ruff | Static code analysis |
| Pytest | Automated testing |
| Pytest-Cov | Code coverage measurement |
| Docker | Application containerization |
| PythonAnywhere | Production hosting |
| SQLite | Persistent application database |

## 3. Continuous Integration (CI)

The CI workflow runs automatically on pushes to the main branch and pull requests.

Pipeline stages:

1. Checkout source code.
2. Install project dependencies.
3. Perform static analysis.
4. Execute automated tests.
5. Generate code coverage reports.
6. Build the Docker image.
7. Perform application smoke testing.

## 4. Continuous Delivery (CD)

The release workflow is triggered by Git version tags, such as v1.0.0 and v1.1.0.

Production deployment currently follows a manual release process:

1. Verify that the CI pipeline has passed.
2. Create a version tag.
3. Update the application source code on PythonAnywhere.
4. Reload the web application.
5. Verify production availability.

Automatic production deployment is a planned improvement.

## 5. Database Protection

The production SQLite database is stored separately from the source code.

Database files are excluded from Git and Docker build contexts. Database backups are created before production updates to reduce the risk of data loss.

## 6. Rollback Strategy

If a release introduces a failure, the application can be restored to a previously verified Git commit and reloaded on PythonAnywhere.

The application database should remain unchanged unless a separately authorized database recovery is necessary.

## 7. Monitoring

Application availability is verified through HTTP requests. GitHub Actions logs and PythonAnywhere error logs are used to investigate failures.

## 8. DORA Metrics

Delivery performance is measured using:

- Deployment Frequency
- Lead Time for Changes
- Change Failure Rate
- Time to Restore

Measurement details are documented in DORA.md.

## 9. Project Links

- Repository: https://github.com/YRadwan5/QR-Attendance-System
- GitHub Actions: https://github.com/YRadwan5/QR-Attendance-System/actions
- Production Application: https://yradwan.pythonanywhere.com

## 10. Conclusion

The DevOps configuration supports continuous integration, automated testing, containerization, versioned releases, and a controlled production deployment process.