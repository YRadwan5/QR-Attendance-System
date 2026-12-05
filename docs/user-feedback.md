
# User Feedback Record

## Project: QR Attendance System

## 1. Objective

Evaluate the usability, functionality, and reliability
of the QR Attendance System from three user perspectives:
Student, Instructor, and Administrator.

## 2. Simulated User Evaluation

The following feedback represents simulated user
evaluation scenarios based on issues identified during
project development.

| User ID | Role | Evaluation Area |
| --- | --- | --- |
| U01 | Student | Mobile QR attendance |
| U02 | Instructor | Attendance management |
| U03 | Administrator | Student management |

## 3. Feedback Summary

### U01 - Student

- Positive feedback: The QR attendance process is simple
  and easy to understand.
- Identified issue: Selecting an image on a mobile device
  may open the camera instead of the file picker.
- Suggested improvement: Provide separate camera capture
  and image upload options.

### U02 - Instructor

- Positive feedback: Course creation and attendance
  management provide a convenient workflow.
- Identified issue: Attendance correction requests should
  display only eligible absent sessions.
- Suggested improvement: Filter correction requests
  according to the student's attendance status.

### U03 - Administrator

- Positive feedback: The administration interface
  provides centralized student account management.
- Identified issue: Administrators need a way to remove
  student accounts without deleting course information.
- Suggested improvement: Add controlled student deletion
  while preserving unrelated course data.

## 4. Feedback-Driven Improvements

| ID | Improvement | Priority |
| --- | --- | --- |
| F01 | Separate camera capture and file upload | High |
| F02 | Filter attendance correction sessions | High |
| F03 | Add administrator student deletion | High |

## 5. Acceptance Criteria

### F01 - Mobile File Selection

Given a student is using a mobile device,
When the student selects the image upload option,
Then the file picker should open independently
of the camera capture option.

### F02 - Attendance Correction

Given a student has attended some course sessions,
When the student submits an attendance correction request,
Then only eligible absent sessions should be displayed.

### F03 - Student Management

Given an administrator manages registered students,
When the administrator deletes a student,
Then the student's associated records should be removed
without deleting unrelated courses.

## 6. Verification and Traceability

The improvements are based on actual development issues.

Final delivery evidence is maintained through GitHub
commits, automated tests, and Jira user stories.

The team must verify the relevant Jira story IDs and
Sprint 4 delivery records before final submission.

## 7. Conclusion

The simulated feedback scenarios highlight three important
areas of improvement: mobile usability, attendance
accuracy, and administrative account management.

These improvements support the reliability and usability
of the QR Attendance System.


## 8. Feedback-to-Story Traceability

| Feedback ID | Jira Story | Improvement | Commit | Implementation Date |
| --- | --- | --- | --- | --- |
| F01 | GG-6 | Fix mobile QR image upload | 1a2e4fc | 2026-11-26 |
| F02 | GG-14 | Restrict correction requests to absent students | 4249d98 | 2026-11-26 |
| F03 | Admin Enhancement | Add controlled user deletion | 1a2e4fc | 2026-11-26 |

## 9. Implementation Evidence

### F01 - Mobile QR Upload

Related Story: GG-6 - Scan QR code

Commit: 1a2e4fc

Implementation Date: November 26, 2026

https://github.com/YRadwan5/QR-Attendance-System/commit/1a2e4fc

### F02 - Attendance Correction

Related Story: GG-14 - Request attendance correction

Commit: 4249d98

Implementation Date: November 26, 2026

https://github.com/YRadwan5/QR-Attendance-System/commit/4249d98

### F03 - Administrator User Deletion

Related Area: Account and Access Management

Commit: 1a2e4fc

Implementation Date: November 26, 2026

https://github.com/YRadwan5/QR-Attendance-System/commit/1a2e4fc

## 10. Verification Summary

All three improvements have corresponding implementation
commits in the GitHub repository.

The final CI pipeline completed successfully with:

- Ruff lint: Passed
- Integration tests: 1 passed
- Code coverage: 86%
- Gherkin acceptance tests: 5 passed
- Docker build and smoke test: Passed

These results confirm overall CI success.
Feature-specific usability checks are separate.

## 11. Feedback and Sprint Records

The feedback scenarios represent simulated user
perspectives based on actual development issues.

Implementation commits are dated November 26, 2026.

Jira story links provide traceability between the
identified issues and related functionality.

Sprint 4 delivery attribution requires confirmation
against the actual sprint execution dates.

## 12. Conclusion

Three development issues resulted in implemented
improvements to mobile usability, attendance correction,
and administrative account management.

The improvements are traceable to actual GitHub commits.
