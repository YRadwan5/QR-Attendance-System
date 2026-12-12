"use strict";

(() => {

    // =====================================================
    // CONFIGURATION
    // =====================================================

    const CONFIG = Object.freeze({

        requestTimeout: 6000,

        minimumRefreshDelay: 120,

        countdownInterval: 200,

        maximumRetryDelay: 5000,

        maximumRetryAfter: 30000,

        maximumQRImageBytes: 250000,

        qrInterval: 3000

    });


    // =====================================================
    // GENERAL HELPERS
    // =====================================================

    function jitter(maximum = 250) {

        return Math.floor(
            Math.random() * maximum
        );

    }


    function retryDelay(failures) {

        return Math.min(

            CONFIG.maximumRetryDelay,

            500 * Math.pow(

                2,

                Math.min(

                    Math.max(failures - 1, 0),

                    10

                )

            ) + jitter()

        );

    }


    function getRetryAfter(response) {

        const value = response.headers.get(

            "Retry-After"

        );

        if (!value) {

            return 0;

        }

        let delay = 0;

        const seconds = Number(value);

        if (

            Number.isFinite(seconds) &&

            seconds >= 0

        ) {

            delay = seconds * 1000;

        } else {

            const timestamp = Date.parse(value);

            if (Number.isFinite(timestamp)) {

                delay = Math.max(

                    0,

                    timestamp - Date.now()

                );

            }

        }

        return Math.max(

            0,

            Math.min(

                CONFIG.maximumRetryAfter,

                delay

            )

        );

    }


    // =====================================================
    // INITIALIZE ACTIVE QR SESSIONS
    // =====================================================

    document.querySelectorAll(".live-qr").forEach(img => {

        const timer = img.parentElement?.querySelector(

            ".qr-timer"

        );

        if (!timer || !img.dataset.url) {

            return;

        }

        const url = img.dataset.url;

        let expires = Number(

            img.dataset.expires

        ) * 1000;

        if (

            !Number.isFinite(expires) ||

            expires <= 0

        ) {

            img.hidden = true;

            timer.textContent = "Invalid session.";

            return;

        }


        // =================================================
        // SESSION STATE
        // =================================================

        let serverTime = null;

        let syncTime = 0;

        let stopped = false;

        let loading = false;

        let suspended = false;

        let generation = 0;

        let currentURL = null;

        let controller = null;

        let refreshTimer = null;

        let countdown = null;

        let expirationTimer = null;

        let validUntil = 0;

        let failures = 0;

        let connectionMessage = "";


        // =================================================
        // SERVER CLOCK SYNCHRONIZATION
        // =================================================

        function estimatedServerTime() {

            if (serverTime === null) {

                return null;

            }

            return serverTime +

                (performance.now() - syncTime);

        }


        function isOnline() {

            return navigator.onLine !== false;

        }


        function canRefresh() {

            return (

                !stopped &&

                !suspended &&

                !document.hidden &&

                isOnline()

            );

        }


        function setTimer(message) {

            if (timer.textContent !== message) {

                timer.textContent = message;

            }

        }


        // =================================================
        // CLEAR REFRESH TIMER
        // =================================================

        function clearRefreshTimer() {

            if (refreshTimer !== null) {

                clearTimeout(refreshTimer);

                refreshTimer = null;

            }

        }


        // =================================================
        // RELEASE QR IMAGE
        // =================================================

        function releaseImage() {

            if (expirationTimer !== null) {

                clearTimeout(expirationTimer);

                expirationTimer = null;

            }

            img.hidden = true;

            img.removeAttribute("src");

            if (currentURL) {

                URL.revokeObjectURL(

                    currentURL

                );

                currentURL = null;

            }

            validUntil = 0;

        }


        // =================================================
        // INVALIDATE PENDING REQUESTS
        // =================================================

        function invalidateRequests() {

            generation++;

            clearRefreshTimer();

            if (controller) {

                controller.abort();

            }

        }


        // =================================================
        // STOP SESSION DISPLAY COMPLETELY
        // =================================================

        function stop(message) {

            if (stopped) {

                return;

            }

            stopped = true;

            invalidateRequests();

            if (countdown !== null) {

                clearInterval(countdown);

                countdown = null;

            }

            releaseImage();

            if (message) {

                setTimer(message);

            }

        }


        // =================================================
        // UPDATE SESSION COUNTDOWN
        // =================================================

        function updateCountdown() {

            if (stopped) {

                return;

            }

            const now = estimatedServerTime();

            if (now === null) {

                if (!isOnline()) {

                    setTimer(

                        "No internet connection."

                    );

                } else if (connectionMessage) {

                    setTimer(connectionMessage);

                }

                return;

            }

            const remaining = Math.max(

                0,

                Math.ceil(

                    (expires - now) / 1000

                )

            );

            if (remaining <= 0) {

                stop("Session expired.");

                return;

            }


            // Never display an expired QR image.

            if (

                validUntil &&

                now >= validUntil

            ) {

                releaseImage();

            }

            const minutes = Math.floor(

                remaining / 60

            );

            const seconds = String(

                remaining % 60

            ).padStart(2, "0");

            let message =

                `Time left: ${minutes}:${seconds}`;

            if (!isOnline()) {

                message += " · Offline";

            } else if (

                document.hidden ||

                suspended

            ) {

                message += " · Paused";

            } else if (connectionMessage) {

                message += ` · ${connectionMessage}`;

            } else if (img.hidden) {

                message += " · Connecting...";

            }

            setTimer(message);

        }


        // =================================================
        // EXACT QR EXPIRATION TIMER
        // =================================================

        function scheduleImageExpiration() {

            if (expirationTimer !== null) {

                clearTimeout(expirationTimer);

                expirationTimer = null;

            }

            const now = estimatedServerTime();

            if (

                now === null ||

                !validUntil

            ) {

                return;

            }

            const delay = validUntil - now;

            if (delay <= 0) {

                releaseImage();

                return;

            }

            expirationTimer = setTimeout(() => {

                expirationTimer = null;

                const currentTime =

                    estimatedServerTime();

                if (

                    currentTime !== null &&

                    validUntil &&

                    currentTime < validUntil

                ) {

                    scheduleImageExpiration();

                    return;

                }

                releaseImage();

                updateCountdown();

            }, Math.ceil(delay));

        }


        // =================================================
        // SCHEDULE NEXT QR REFRESH
        // =================================================

        function schedule(delay) {

            clearRefreshTimer();

            if (!canRefresh()) {

                return;

            }

            refreshTimer = setTimeout(() => {

                refreshTimer = null;

                refreshQR();

            }, Math.max(

                CONFIG.minimumRefreshDelay,

                delay

            ));

        }


        // =================================================
        // REFRESH QR CODE
        // =================================================

        async function refreshQR() {

            if (

                !canRefresh() ||

                loading

            ) {

                return;

            }

            const estimatedNow =

                estimatedServerTime();

            if (

                estimatedNow !== null &&

                estimatedNow >= expires

            ) {

                stop("Session expired.");

                return;

            }

            loading = true;

            const requestGeneration = generation;

            const requestController =

                new AbortController();

            controller = requestController;

            const requestStarted =

                performance.now();

            const timeout = setTimeout(

                () => requestController.abort(),

                CONFIG.requestTimeout

            );

            let nextDelay = null;

            try {

                const requestURL = new URL(

                    url,

                    window.location.origin

                );


                // =========================================
                // SECURITY VALIDATION
                // =========================================

                if (

                    requestURL.origin !==

                    window.location.origin

                ) {

                    stop("Invalid QR request.");

                    return;

                }

                const response = await fetch(

                    requestURL.toString(),

                    {

                        method: "GET",

                        credentials: "same-origin",

                        cache: "no-store",

                        signal: requestController.signal

                    }

                );

                const headersReceived =

                    performance.now();

                if (

                    !canRefresh() ||

                    generation !== requestGeneration

                ) {

                    return;

                }


                // =========================================
                // SESSION STOPPED OR EXPIRED
                // =========================================

                if (

                    response.status === 401 ||

                    response.status === 403 ||

                    response.status === 404 ||

                    response.redirected

                ) {

                    stop(

                        "Session stopped or expired."

                    );

                    return;

                }


                // =========================================
                // SERVER BUSY
                // =========================================

                if (

                    response.status === 429 ||

                    response.status === 503

                ) {

                    failures++;

                    releaseImage();

                    connectionMessage =

                        "Server busy. Retrying...";

                    nextDelay = Math.min(

                        CONFIG.maximumRetryAfter,

                        Math.max(

                            getRetryAfter(response),

                            retryDelay(failures)

                        ) + jitter(200)

                    );

                    return;

                }

                if (!response.ok) {

                    throw new Error(

                        "QR unavailable"

                    );

                }


                // =========================================
                // VALIDATE IMAGE CONTENT TYPE
                // =========================================

                const contentType =

                    response.headers.get(

                        "Content-Type"

                    ) || "";

                if (

                    !contentType

                        .toLowerCase()

                        .startsWith("image/png")

                ) {

                    throw new Error(

                        "Invalid QR image"

                    );

                }

                const contentLength =

                    response.headers.get(

                        "Content-Length"

                    );

                if (contentLength !== null) {

                    const size = Number(contentLength);

                    if (

                        Number.isFinite(size) &&

                        size > CONFIG.maximumQRImageBytes

                    ) {

                        throw new Error(

                            "QR image is too large"

                        );

                    }

                }


                // =========================================
                // VALIDATE SERVER TIMING HEADERS
                // =========================================

                const reportedServerTime = Number(

                    response.headers.get(

                        "X-Server-Time"

                    )

                );

                const nextRefresh = Number(

                    response.headers.get(

                        "X-QR-Next-Refresh"

                    )

                );

                const sessionExpires = Number(

                    response.headers.get(

                        "X-Session-Expires"

                    )

                );

                if (

                    !Number.isFinite(reportedServerTime) ||

                    !Number.isFinite(nextRefresh) ||

                    !Number.isFinite(sessionExpires) ||

                    reportedServerTime <= 0 ||

                    nextRefresh <= 0 ||

                    sessionExpires <= 0 ||

                    nextRefresh >

                        reportedServerTime + CONFIG.qrInterval

                ) {

                    throw new Error(

                        "Invalid server timing"

                    );

                }


                // =========================================
                // SYNCHRONIZE SERVER CLOCK
                // =========================================

                const roundTripTime =

                    headersReceived - requestStarted;

                const latency =

                    Math.max(0, roundTripTime / 2);

                serverTime =

                    reportedServerTime + latency;

                syncTime = headersReceived;

                expires = sessionExpires;

                const blob = await response.blob();

                if (

                    !canRefresh() ||

                    generation !== requestGeneration

                ) {

                    return;

                }

                const now = estimatedServerTime();

                if (

                    now === null ||

                    now >= expires

                ) {

                    stop("Session expired.");

                    return;

                }


                // =========================================
                // IGNORE OLD QR RESPONSES
                // =========================================

                if (now >= nextRefresh) {

                    releaseImage();

                    nextDelay =

                        CONFIG.minimumRefreshDelay

                        + jitter(100);

                    return;

                }

                if (

                    !blob.size ||

                    blob.size > CONFIG.maximumQRImageBytes

                ) {

                    throw new Error(

                        "Invalid QR image size"

                    );

                }


                // =========================================
                // DISPLAY NEW QR
                // =========================================

                const newURL = URL.createObjectURL(

                    blob

                );

                releaseImage();

                currentURL = newURL;

                validUntil = Math.min(

                    nextRefresh,

                    expires

                );

                img.src = currentURL;

                img.hidden = false;

                failures = 0;

                connectionMessage = "";

                scheduleImageExpiration();

                updateCountdown();


                // =========================================
                // SCHEDULE NEXT QR SLOT
                // =========================================

                const currentTime =

                    estimatedServerTime();

                if (currentTime !== null) {

                    nextDelay = Math.max(

                        CONFIG.minimumRefreshDelay,

                        validUntil - currentTime

                    );

                }

            } catch (error) {

                if (

                    !canRefresh() ||

                    generation !== requestGeneration

                ) {

                    return;

                }

                failures++;

                releaseImage();

                connectionMessage =

                    "Connection interrupted. Reconnecting...";

                nextDelay = retryDelay(

                    failures

                );

            } finally {

                clearTimeout(timeout);

                if (

                    controller === requestController

                ) {

                    controller = null;

                }

                loading = false;

                if (canRefresh()) {

                    if (

                        generation !== requestGeneration

                    ) {

                        schedule(

                            jitter(200)

                        );

                    } else if (

                        nextDelay !== null

                    ) {

                        schedule(nextDelay);

                    } else if (img.hidden) {

                        schedule(

                            CONFIG.minimumRefreshDelay

                        );

                    }

                }

                updateCountdown();

            }

        }


        // =================================================
        // PAUSE QR DISPLAY
        // =================================================

        function pauseDisplay(message) {

            if (stopped) {

                return;

            }

            invalidateRequests();

            releaseImage();

            connectionMessage = message || "";

            updateCountdown();

        }


        // =================================================
        // RESUME QR DISPLAY
        // =================================================

        function resumeDisplay() {

            if (!canRefresh()) {

                return;

            }

            const now = estimatedServerTime();

            if (

                now !== null &&

                now >= expires

            ) {

                stop("Session expired.");

                return;

            }

            failures = 0;

            connectionMessage = "Reconnecting...";

            releaseImage();

            updateCountdown();

            if (!loading) {

                schedule(

                    jitter(200)

                );

            }

        }


        // =================================================
        // NETWORK DISCONNECTION
        // =================================================

        window.addEventListener("offline", () => {

            pauseDisplay(

                "No internet connection."

            );

        });


        // =================================================
        // NETWORK RECONNECTION
        // =================================================

        window.addEventListener("online", () => {

            resumeDisplay();

        });


        // =================================================
        // TAB VISIBILITY
        // =================================================

        document.addEventListener(

            "visibilitychange",

            () => {

                if (stopped) {

                    return;

                }

                if (document.hidden) {

                    pauseDisplay("Paused");

                } else {

                    resumeDisplay();

                }

            }

        );


        // =================================================
        // HANDLE QR IMAGE ERROR
        // =================================================

        img.addEventListener("error", () => {

            if (

                stopped ||

                !currentURL ||

                !canRefresh()

            ) {

                return;

            }

            failures++;

            releaseImage();

            connectionMessage =

                "Unable to display QR. Retrying...";

            updateCountdown();

            schedule(

                retryDelay(failures)

            );

        });


        // =================================================
        // START COUNTDOWN
        // =================================================

        function startCountdown() {

            if (

                stopped ||

                countdown !== null

            ) {

                return;

            }

            countdown = setInterval(

                updateCountdown,

                CONFIG.countdownInterval

            );

        }


        // =================================================
        // PAGE CLEANUP
        // =================================================

        window.addEventListener("pagehide", () => {

            suspended = true;

            pauseDisplay("Paused");

            if (countdown !== null) {

                clearInterval(countdown);

                countdown = null;

            }

        });


        // =================================================
        // RESTORE FROM BROWSER BACK-FORWARD CACHE
        // =================================================

        window.addEventListener("pageshow", event => {

            if (

                !event.persisted ||

                stopped

            ) {

                return;

            }

            suspended = false;

            startCountdown();

            resumeDisplay();

        });


        // =================================================
        // INITIAL START
        // =================================================

        img.hidden = true;

        img.removeAttribute("src");

        setTimer("Loading session...");

        startCountdown();

        if (canRefresh()) {

            refreshQR();

        } else {

            updateCountdown();

        }

    });

})();

// =========================================================
// STUDENT ENROLLMENT AND EXCEL IMPORT
// =========================================================

(() => {

    const IMPORT_BATCH_SIZE = 25;


    // =====================================================
    // GENERAL HELPERS
    // =====================================================

    async function sendRequest(url, data) {

        const response = await fetch(url, {

            method: "POST",

            body: data,

            credentials: "same-origin",

            cache: "no-store"

        });

        let result;

        try {

            result = await response.json();

        } catch (error) {

            throw new Error(
                "Invalid server response. Please try again."
            );

        }

        if (!response.ok) {

            throw new Error(

                result.message ||

                "The request could not be completed."

            );

        }

        return result;

    }


    function showMessage(element, message, type = "") {

        if (!element) {
            return;
        }

        element.textContent = message;

        element.dataset.state = type;

    }


    function setVisible(element, visible) {

        if (element) {

            element.hidden = !visible;

        }

    }


    function addOption(select, value, label) {

        const option = document.createElement(
            "option"
        );

        option.value = String(value);

        option.textContent = label;

        select.appendChild(option);

    }


    function appendCell(row, value) {

        const cell = document.createElement("td");

        cell.textContent = String(
            value ?? ""
        );

        row.appendChild(cell);

        return cell;

    }


    // =====================================================
    // INDIVIDUAL STUDENT ENROLLMENT
    // =====================================================

    document.querySelectorAll(
        ".student-enrollment-form"
    ).forEach(form => {

        const studentInput = form.elements.student;

        const nameInput = form.elements.name;

        const groupInput = form.elements.group;

        const courseInput = form.elements.course;

        const csrfInput = form.elements.csrf;

        const lookupButton = form.querySelector(
            "[data-student-lookup]"
        );

        const submitButton = form.querySelector(
            "[data-enroll-submit]"
        );

        const newFields = form.querySelector(
            "[data-new-student-fields]"
        );

        const message = form.querySelector(
            "[data-enrollment-status]"
        );

        if (
            !studentInput ||
            !nameInput ||
            !groupInput ||
            !courseInput ||
            !csrfInput ||
            !lookupButton ||
            !submitButton ||
            !newFields ||
            !message
        ) {

            return;

        }

        let generation = 0;

        let lookupTimer = null;

        let studentState = null;

        let checkedValue = "";


        function showNewFields(visible) {

            newFields.hidden = !visible;

            nameInput.disabled = !visible;

            groupInput.disabled = !visible;

            nameInput.required = visible;

            groupInput.required = visible;

        }


        function resetLookup() {

            generation += 1;

            clearTimeout(lookupTimer);

            studentState = null;

            checkedValue = "";

            submitButton.disabled = true;

            lookupButton.disabled = false;

            nameInput.value = "";

            groupInput.value = "";

            showNewFields(false);

        }


        async function lookupStudent() {

            clearTimeout(lookupTimer);

            const key = studentInput.value.trim();

            const current = ++generation;

            studentState = null;

            checkedValue = "";

            submitButton.disabled = true;

            showNewFields(false);

            if (!key) {

                showMessage(

                    message,

                    "Enter a student ID.",

                    "info"

                );

                return;

            }

            lookupButton.disabled = true;

            showMessage(

                message,

                "Searching for student...",

                "loading"

            );

            const data = new FormData();

            data.set("course", courseInput.value);

            data.set("csrf", csrfInput.value);

            data.set("student", key);

            try {

                const result = await sendRequest(

                    "/student-lookup",

                    data

                );

                if (

                    current !== generation ||

                    studentInput.value.trim() !== key

                ) {

                    return;

                }

                checkedValue = key;

                if (result.exists) {

                    studentState = "existing";

                    showNewFields(false);

                    if (result.enrolled) {

                        studentState = "enrolled";

                        submitButton.disabled = true;

                        showMessage(

                            message,

                            `${result.name} is already enrolled.`,

                            "info"

                        );

                        return;

                    }

                    submitButton.textContent = "Add Student";

                    submitButton.disabled = false;

                    showMessage(

                        message,

                        `${result.name} | Group: ${
                            result.group || "Unassigned"
                        }`,

                        "success"

                    );

                } else {

                    studentState = "new";

                    showNewFields(true);

                    submitButton.textContent =
                        "Create Account & Add Student";

                    submitButton.disabled = false;

                    showMessage(

                        message,

                        "Student not found. Enter the name and group to create an account.",

                        "info"

                    );

                }

            } catch (error) {

                if (current !== generation) {

                    return;

                }

                studentState = null;

                submitButton.disabled = true;

                showMessage(

                    message,

                    error.message,

                    "error"

                );

            } finally {

                if (current === generation) {

                    lookupButton.disabled = false;

                }

            }

        }


        studentInput.addEventListener("input", () => {

            resetLookup();

            showMessage(message, "");

            if (
                studentInput.value.trim().length >= 3
            ) {

                lookupTimer = setTimeout(

                    lookupStudent,

                    500

                );

            }

        });

                courseInput.addEventListener("change", () => {

            resetLookup();

            if (studentInput.value.trim()) {

                lookupStudent();

            } else {

                showMessage(message, "");

            }

        });

        lookupButton.addEventListener(

            "click",

            lookupStudent

        );


        form.addEventListener("submit", event => {

            const key = studentInput.value.trim();

            if (

                !studentState ||

                checkedValue !== key

            ) {

                event.preventDefault();

                lookupStudent();

                return;

            }

            if (studentState === "enrolled") {

                event.preventDefault();

                return;

            }

            if (

                studentState === "new" &&

                !form.reportValidity()

            ) {

                event.preventDefault();

            }

        });


        resetLookup();

    });


    // =====================================================
    // BULK EXCEL IMPORT
    // =====================================================

    document.querySelectorAll(
        ".student-import-form"
    ).forEach(form => {

        const fileInput = form.elements.file;

        const courseInput = form.elements.course;

        const csrfInput = form.elements.csrf;

        const previewButton = form.querySelector(
            "[data-import-preview]"
        );

        const confirmButton = form.querySelector(
            "[data-import-confirm]"
        );

        const message = form.querySelector(
            "[data-import-status]"
        );

        const summaryElement = form.querySelector(
            "[data-import-summary]"
        );

        const resultPanel = form.querySelector(
            "[data-import-results]"
        );

        const tableBody = form.querySelector(
            "[data-import-table-body]"
        );

        const errorsElement = form.querySelector(
            "[data-import-errors]"
        );

        const mappingPanel = form.querySelector(
            "[data-import-mapping]"
        );

        const sheetSelect = form.elements.sheet;

        const headerSelect = form.elements.has_header;

        const mappingSelects = {

            student_id: form.elements.map_student_id,

            name: form.elements.map_name,

            group: form.elements.map_group

        };

        if (

            !fileInput ||

            !courseInput ||

            !csrfInput ||

            !previewButton ||

            !confirmButton ||

            !message ||

            !summaryElement ||

            !resultPanel ||

            !tableBody ||

            !errorsElement ||

            !mappingPanel ||

            !sheetSelect ||

            !headerSelect ||

            Object.values(mappingSelects).some(
                select => !select
            )

        ) {

            return;

        }

        let preview = null;

        let processing = false;

        let requestGeneration = 0;

        let mappingChanged = false;

        let headerChanged = false;


        // =================================================
        // RESET PREVIEW
        // =================================================

        function clearResults() {

            requestGeneration += 1;

            preview = null;

            confirmButton.disabled = true;

            tableBody.replaceChildren();

            errorsElement.replaceChildren();

            summaryElement.textContent = "";

            setVisible(resultPanel, false);

        }


        function resetMapping() {

            mappingChanged = false;

            headerChanged = false;

            sheetSelect.replaceChildren();

            addOption(

                sheetSelect,

                "",

                "Automatic worksheet"

            );

            headerSelect.value = "auto";

            Object.values(mappingSelects).forEach(
                select => {

                    select.replaceChildren();

                    addOption(

                        select,

                        "",

                        "Select column"

                    );

                }
            );

            setVisible(mappingPanel, false);

        }


        function setBusy(busy) {

            courseInput.disabled = busy;

            processing = busy;

            fileInput.disabled = busy;

            sheetSelect.disabled = busy;

            headerSelect.disabled = busy;

            Object.values(mappingSelects).forEach(
                select => {

                    select.disabled = busy;

                }
            );

            previewButton.disabled = busy;

            confirmButton.disabled = (

                busy ||

                !preview ||

                preview.status !== "ready" ||

                !preview.students.some(
                    student => student.importable
                )

            );

        }


        // =================================================
        // DISPLAY COLUMN SELECTION
        // =================================================

        function renderMapping(result) {

            sheetSelect.replaceChildren();

            for (const sheet of result.sheets || []) {

                addOption(

                    sheetSelect,

                    sheet,

                    sheet

                );

            }

            sheetSelect.value = result.sheet || "";

            headerSelect.value = result.has_header

                ? "true"

                : "false";

            for (

                const [key, select]

                of Object.entries(mappingSelects)

            ) {

                select.replaceChildren();

                addOption(

                    select,

                    "",

                    "Select column"

                );

                for (

                    const column of result.columns || []

                ) {

                    const examples = (

                        column.examples || []

                    ).filter(Boolean).slice(0, 2).join(" / ");

                    const label = [

                        `Column ${column.letter}`,

                        column.header || "",

                        examples

                    ].filter(Boolean).join(" — ");

                    addOption(

                        select,

                        column.index,

                        label

                    );

                }

                if (result.mapping?.[key]) {

                    select.value = String(
                        result.mapping[key]
                    );

                }

            }

            setVisible(mappingPanel, true);

            mappingChanged = false;

            headerChanged = false;

        }


        // =================================================
        // DISPLAY IMPORT PREVIEW
        // =================================================

        function renderPreview(result) {

            tableBody.replaceChildren();

            errorsElement.replaceChildren();

            summaryElement.textContent = "";

            if (result.status === "mapping_required") {

                setVisible(resultPanel, false);

                showMessage(

                    message,

                    "Could not identify all columns. Select the ID, Name and Group columns, then preview again.",

                    "warning"

                );

                confirmButton.disabled = true;

                return;

            }

            const summary = result.summary || {};

            summaryElement.textContent = [

                `Total rows: ${summary.total || 0}`,

                `New accounts: ${summary.new_accounts || 0}`,

                `Existing accounts: ${summary.existing_accounts || 0}`,

                `Already enrolled: ${summary.already_enrolled || 0}`,

                `Duplicates: ${summary.duplicates || 0}`,

                `Invalid: ${
                    (summary.invalid || 0) +
                    (summary.blocked || 0)
                }`,

                `Warnings: ${summary.conflicts || 0}`,

                `Ready to import: ${summary.importable || 0}`

            ].join(" | ");

            const fragment = document.createDocumentFragment();

            const statusLabels = {

                new_account: "Create account",

                existing_account: "Enroll existing student",

                already_enrolled: "Already enrolled",

                invalid: "Invalid record"

            };

            for (const student of result.students || []) {

                const row = document.createElement("tr");

                row.dataset.status = student.status || "";

                appendCell(row, student.row);

                appendCell(row, student.student_id);

                appendCell(row, student.name);

                appendCell(row, student.group);

                appendCell(

                    row,

                    statusLabels[student.status] ||

                    student.status ||

                    ""

                );

                const warnings = [

                    ...(student.warnings || [])

                ];

                if (

                    student.existing_name &&

                    student.existing_name !== student.name

                ) {

                    warnings.push(

                        `Current name: ${student.existing_name}`

                    );

                }

                if (

                    student.existing_group !== undefined &&

                    student.existing_group !== student.group

                ) {

                    warnings.push(

                        `Current group: ${
                            student.existing_group || "Unassigned"
                        }`

                    );

                }

                appendCell(

                    row,

                    warnings.join(" | ")

                );

                fragment.appendChild(row);

            }

            tableBody.appendChild(fragment);

            for (const error of result.errors || []) {

                const item = document.createElement("li");

                item.textContent =

                    `Row ${error.row}: ${error.message}`;

                errorsElement.appendChild(item);

            }

            for (

                const duplicate

                of result.duplicates || []

            ) {

                const item = document.createElement("li");

                item.textContent =

                    `Row ${duplicate.row}: Duplicate ID ${
                        duplicate.student_id
                    } — skipped.`;

                errorsElement.appendChild(item);

            }

            setVisible(resultPanel, true);

            const validCount = (

                result.students || []

            ).filter(

                student => student.importable

            ).length;

            confirmButton.textContent =

                `Import ${validCount} Students`;

            showMessage(

                message,

                validCount

                    ? "Review the results before importing."

                    : "No new enrollment is required.",

                validCount ? "success" : "info"

            );

        }


        // =================================================
        // REQUEST EXCEL PREVIEW
        // =================================================

        async function requestPreview() {

            if (processing) {
                return;
            }

            const file = fileInput.files?.[0];

            if (!file) {

                showMessage(

                    message,

                    "Select an Excel file first.",

                    "error"

                );

                return;

            }

            if (

                !file.name.toLowerCase().endsWith(".xlsx")

            ) {

                showMessage(

                    message,

                    "Only .xlsx files are supported.",

                    "error"

                );

                return;

            }

            if (file.size > 1400000) {

                showMessage(

                    message,

                    "The maximum Excel file size is 1.4 MB.",

                    "error"

                );

                return;

            }

            const data = new FormData();

            data.set("course", courseInput.value);

            data.set("csrf", csrfInput.value);

            data.set("file", file);

            if (sheetSelect.value) {

                data.set(

                    "sheet",

                    sheetSelect.value

                );

            }

            if (headerSelect.value !== "auto") {

                data.set(

                    "has_header",

                    headerSelect.value

                );

            }

            if (mappingChanged) {

                const mapping = {};

                for (

                    const [key, select]

                    of Object.entries(mappingSelects)

                ) {

                    const value = Number(select.value);

                    if (

                        !Number.isInteger(value) ||

                        value < 1

                    ) {

                        showMessage(

                            message,

                            "Select all three columns.",

                            "error"

                        );

                        return;

                    }

                    mapping[key] = value;

                }

                if (

                    new Set(

                        Object.values(mapping)

                    ).size !== 3

                ) {

                    showMessage(

                        message,

                        "Choose a different column for each field.",

                        "error"

                    );

                    return;

                }

                data.set(

                    "mapping",

                    JSON.stringify(mapping)

                );

            }

            clearResults();

            const current = requestGeneration;

            setBusy(true);

            showMessage(

                message,

                "Analyzing Excel file...",

                "loading"

            );

            try {

                const result = await sendRequest(

                    "/student-import/preview",

                    data

                );

                if (current !== requestGeneration) {

                    return;

                }

                preview = result;

                renderMapping(result);

                renderPreview(result);

            } catch (error) {

                if (current !== requestGeneration) {

                    return;

                }

                preview = null;

                showMessage(

                    message,

                    error.message,

                    "error"

                );

            } finally {

                setBusy(false);

            }

        }


        // =================================================
        // CONFIRM IMPORT
        // =================================================

        async function confirmImport() {

            if (

                processing ||

                !preview ||

                preview.status !== "ready"

            ) {

                return;

            }

            const students = preview.students

                .filter(student => student.importable)

                .map(student => ({

                    student_id: student.student_id,

                    name: student.name,

                    group: student.group

                }));

            if (!students.length) {

                return;

            }

            const accepted = window.confirm(

                `Import ${students.length} students into this course? ` +

                "Existing accounts and passwords will not be changed."

            );

            if (!accepted) {

                return;

            }

            let created = 0;

            let enrolled = 0;

            let skipped = 0;

            let processed = 0;

            setBusy(true);

            try {

                for (

                    let offset = 0;

                    offset < students.length;

                    offset += IMPORT_BATCH_SIZE

                ) {

                    const batch = students.slice(

                        offset,

                        offset + IMPORT_BATCH_SIZE

                    );

                    showMessage(

                        message,

                        `Importing ${processed} / ${
                            students.length
                        } students...`,

                        "loading"

                    );

                    const data = new FormData();

                    data.set(

                        "course",

                        courseInput.value

                    );

                    data.set(

                        "csrf",

                        csrfInput.value

                    );

                    data.set(

                        "rows",

                        JSON.stringify(batch)

                    );

                    const result = await sendRequest(

                        "/student-import/commit",

                        data

                    );

                    created += Number(

                        result.created || 0

                    );

                    enrolled += Number(

                        result.enrolled || 0

                    );

                    skipped += Number(

                        result.skipped || 0

                    );

                    processed += batch.length;

                }

                preview = null;

                showMessage(

                    message,

                    `Import completed: ${created} new accounts, ` +

                    `${enrolled} enrollments, ${skipped} skipped. ` +

                    "Refresh the page to update the student roster.",

                    "success"

                );

                summaryElement.textContent = [

                    `Processed: ${processed}`,

                    `Accounts created: ${created}`,

                    `Students enrolled: ${enrolled}`,

                    `Skipped: ${skipped}`

                ].join(" | ");

                confirmButton.textContent = "Import Completed";

            } catch (error) {

                preview = null;

                showMessage(

                    message,

                    `Import stopped after ${processed} acknowledged records. ` +

                    `${error.message} ` +

                    "Preview the file again before retrying.",

                    "error"

                );

            } finally {

                setBusy(false);

                confirmButton.disabled = true;

            }

        }


        // =================================================
        // EVENT LISTENERS
        // =================================================

        form.addEventListener("submit", event => {

            event.preventDefault();

            requestPreview();

        });


        confirmButton.addEventListener(

            "click",

            confirmImport

        );

                courseInput.addEventListener("change", () => {

            clearResults();

            showMessage(

                message,

                "Course changed. Preview the file again.",

                "info"

            );

        });

        fileInput.addEventListener("change", () => {

            clearResults();

            resetMapping();

            showMessage(message, "");

            confirmButton.textContent = "Import Students";

        });


        sheetSelect.addEventListener("change", () => {

            clearResults();

            mappingChanged = false;

            headerChanged = false;

            headerSelect.value = "auto";

            Object.values(mappingSelects).forEach(
                select => {

                    select.value = "";

                }
            );

            showMessage(

                message,

                "Worksheet changed. Preview the file again.",

                "info"

            );

        });


        headerSelect.addEventListener("change", () => {

            clearResults();

            mappingChanged = false;

            headerChanged = true;

            Object.values(mappingSelects).forEach(
                select => {

                    select.value = "";

                }
            );

            showMessage(

                message,

                "Header setting changed. Preview the file again.",

                "info"

            );

        });


        Object.values(mappingSelects).forEach(
            select => {

                select.addEventListener("change", () => {

                    clearResults();

                    mappingChanged = true;

                    showMessage(

                        message,

                        "Column selection changed. Preview again.",

                        "info"

                    );

                });

            }
        );


        clearResults();

        resetMapping();

        setBusy(false);

    });

})();



// =========================================================
// V6 — GROUP SELECTION AND ATTENDANCE REVOCATION
// =========================================================

(() => {

    document.querySelectorAll("[data-v6-group-form]").forEach(form => {

        const course = form.elements.course;

        const group = form.querySelector("[data-v6-group]");

        const submit = form.querySelector("[data-v6-group-submit]");

        const status = form.querySelector("[data-v6-group-status]");

        const source = form.querySelector("[data-v6-group-options]");

        if (!course || !group || !submit || !status || !source) return;

        function updateGroups() {

            group.replaceChildren(
                new Option("Select an available group", "")
            );

            const groups = [...new Set(
                [...source.querySelectorAll("[data-course][data-group]")]
                    .filter(item => item.dataset.course === course.value)
                    .map(item => item.dataset.group)
                    .filter(value =>
                        /^G[1-9][0-9]{0,2}-[1-9][0-9]{0,2}$/.test(value)
                    )
            )];

            for (const value of groups) {

                group.add(new Option(value, value));

            }

            group.disabled = !groups.length;

            submit.disabled = true;

            status.textContent = groups.length
                ? ""
                : "No available groups. Start a week or check existing group sessions.";

        }

        course.addEventListener("change", updateGroups);

        group.addEventListener("change", () => {

            submit.disabled = group.disabled || !group.value;

        });

        form.addEventListener("submit", event => {

            if (group.disabled || !group.value) {

                event.preventDefault();

            }

        });

        updateGroups();

    });


    // =====================================================
    // ATTENDANCE REVOCATION
    // =====================================================

    document.querySelectorAll("[data-v6-revoke-form]").forEach(form => {

        const student = form.elements.student_id;

        const reason = form.elements.reason;

        const session = form.elements.expected_session;

        const identity = form.elements.expected_student;

        const course = form.elements.course;

        const week = form.elements.week;

        const csrf = form.elements.csrf;

        const lookup = form.querySelector("[data-v6-revoke-lookup]");

        const status = form.querySelector("[data-v6-revoke-status]");

        const submit = form.querySelector("[data-v6-revoke-submit]");

        if (![student, reason, session, identity, course, week, csrf,
              lookup, status, submit].every(Boolean)) return;

        let generation = 0;

        let controller = null;

        let checked = "";

        function reset() {

            generation++;

            if (controller) controller.abort();

            controller = null;

            checked = "";

            session.value = "";

            identity.value = "";

            submit.disabled = true;

            lookup.disabled = false;

            status.textContent = "";

        }

        function updateSubmit() {

            submit.disabled =
                !checked ||
                checked !== student.value.trim() ||
                !session.value ||
                !identity.value ||
                !reason.value.trim();

        }

        student.addEventListener("input", reset);

        reason.addEventListener("input", updateSubmit);

        lookup.addEventListener("click", async () => {

            reset();

            const key = student.value.trim();

            if (!key) {

                status.textContent = "Enter a student ID.";

                return;

            }

            const current = generation;

            const request = new AbortController();

            controller = request;

            const timeout = setTimeout(
                () => request.abort(),
                8000
            );

            lookup.disabled = true;

            status.textContent = "Searching for attendance...";

            const data = new FormData();

            data.set("course", course.value);

            data.set("week", week.value);

            data.set("csrf", csrf.value);

            data.set("student_id", key);

            try {

                const response = await fetch("/attendance-lookup", {

                    method: "POST",

                    credentials: "same-origin",

                    cache: "no-store",

                    body: data,

                    signal: request.signal

                });

                const result = await response.json();

                if (
                    current !== generation ||
                    student.value.trim() !== key
                ) return;

                if (!response.ok) {

                    throw new Error(
                        result.message || "Attendance lookup failed."
                    );

                }

                if (result.status !== "Present") {

                    status.textContent = result.name
                        ? `${result.name} | ${result.status || "No attendance record"}`
                        : (result.message || "No attendance record found.");

                    return;

                }

                const sessionId = String(result.session ?? "");

                const studentId = String(result.student ?? "");

                if (
                    !/^[1-9][0-9]*$/.test(sessionId) ||
                    !/^[1-9][0-9]*$/.test(studentId) ||
                    !result.name
                ) {

                    throw new Error("Invalid attendance record.");

                }

                checked = key;

                session.value = sessionId;

                identity.value = studentId;

                status.textContent =
                    `${result.name} | ID: ${result.student_id || key} | Present`
                    + (result.attended_group
                        ? ` | Group: ${result.attended_group}`
                        : "")
                    + (result.recorded
                        ? ` | ${result.recorded}`
                        : "");

                updateSubmit();

            } catch (error) {

                if (current !== generation) return;

                status.textContent = error.name === "AbortError"
                    ? "Request timed out. Please try again."
                    : (error.message || "Attendance lookup failed.");

            } finally {

                clearTimeout(timeout);

                if (current === generation) {

                    controller = null;

                    lookup.disabled = false;

                }

            }

        });

        form.addEventListener("submit", event => {

            updateSubmit();

            if (submit.disabled) {

                event.preventDefault();

                event.stopImmediatePropagation();

            }

        }, true);

        reset();

    });

})();
