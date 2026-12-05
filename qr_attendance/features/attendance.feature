Feature: QR Code Attendance
  As a student
  I want to record attendance using a valid QR code
  So that my attendance is recorded correctly

  Scenario: Successful attendance
    Given an active attendance session
    When an enrolled student submits the valid QR code
    Then attendance should be recorded successfully
    And exactly 1 attendance record should exist

  Scenario: Prevent duplicate attendance
    Given an active attendance session
    When an enrolled student submits the same QR code twice
    Then duplicate attendance should be rejected
    And exactly 1 attendance record should exist

  Scenario: Reject expired sessions
    Given an expired attendance session
    When an enrolled student submits the valid QR code
    Then the expired session should be rejected
    And exactly 0 attendance records should exist

  Scenario: Reject unenrolled students
    Given an active attendance session
    When an unenrolled student submits the valid QR code
    Then the unenrolled student should be rejected
    And exactly 0 attendance records should exist

  Scenario: Reject unauthenticated attendance
    Given an active attendance session
    When an unauthenticated user submits the QR code
    Then the user should be redirected to login
    And exactly 0 attendance records should exist