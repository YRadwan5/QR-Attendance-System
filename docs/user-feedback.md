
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
