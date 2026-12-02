# QR Attendance System — DevOps and DORA Metrics

## 1. Project Information

- **Project:** QR Attendance System
- **Backend:** Python and FastAPI
- **Database:** SQLite
- **Hosting:** PythonAnywhere
- **Version Control:** GitHub
- **Continuous Integration:** GitHub Actions
- **Containerization:** Docker

## 2. CI Pipeline

The CI pipeline is configured to run automatically whenever changes are pushed to the main branch or a pull request is created.

The pipeline includes:

1. Source code checkout.
2. Python environment configuration.
3. Dependency installation.
4. Static analysis using Ruff.
5. Automated integration testing using pytest.
6. Code coverage reporting.
7. Docker image building.
8. Application smoke testing.

## 3. DORA Metrics

| Metric | Description | Measurement |
|---|---|---|
| Deployment Frequency | Frequency of successful production deployments | Pending verification |
| Lead Time for Changes | Time between a code commit and its production deployment | Pending verification |
| Change Failure Rate | Percentage of deployments requiring corrective action | Pending verification |
| Time to Restore | Time required to recover from a production failure | Pending verification |

## 4. Deployment Strategy

The production application is hosted on PythonAnywhere. Source code changes are maintained on GitHub and deployed by updating the server repository and reloading the web application.

The production database is stored separately from the source code to preserve existing user accounts, courses, and attendance records during deployment.

## 5. Continuous Integration and Quality Assurance

Automated testing and static analysis are used to identify application errors before deployment. Docker provides an isolated environment for validating application startup without modifying the production database.

## 6. Project Links

- GitHub Repository: https://github.com/YRadwan5/QR-Attendance-System
- CI Pipeline: https://github.com/YRadwan5/QR-Attendance-System/actions
- Live Application: https://yradwan.pythonanywhere.com

## 7. Conclusion

The configured DevOps pipeline supports automated validation, reproducible packaging, and safer software delivery. Deployment metrics should be collected from actual GitHub and PythonAnywhere activity to evaluate and improve the team's delivery performance.