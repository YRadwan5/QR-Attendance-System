"use strict";

(() => {

    // =====================================================
    // ELEMENTS
    // =====================================================

    const form = document.getElementById("scan");
    const openCamera = document.getElementById("camera");
    const video = document.getElementById("video");
    const canvas = document.getElementById("canvas");
    const status = document.getElementById("camera-status");
    const stopButton = document.getElementById("stop-camera");

    if (
        !form ||
        !openCamera ||
        !video ||
        !canvas ||
        !status ||
        !stopButton
    ) {
        return;
    }


    // =====================================================
    // CONFIGURATION
    // =====================================================

    const CONFIG = Object.freeze({

        frameSize: 640,

        highFrameSize: 960,

        jpegQuality: 0.70,

        nativeScanInterval: 150,

        softwareScanInterval: 220,

        fallbackScanInterval: 1200,

        fallbackEscalationDelay: 8000,

        fallbackMinimumInterval: 3000,

        requestTimeout: 12000,

        maximumBackoff: 5000,

        maximumRetryAfter: 30000,

        successReloadDelay: 1200,

        maximumTokenLength: 512,

        maximumFrameBytes: 1000000

    });


    // =====================================================
    // SCANNER STATE
    // =====================================================

    let stream = null;

    let generation = 0;

    let controller = null;

    let reloadTimer = null;

    let completed = false;

    let context = null;
        // =====================================================
    // DEVICE SIMILARITY SIGNAL
    // =====================================================

    let deviceSignal = "";

    function getDevicePlatform() {

        const ua = navigator.userAgent || "";

        const touchPoints =
            navigator.maxTouchPoints || 0;

        if (/Android/i.test(ua)) {

            return "android";

        }

        if (
            /iPhone|iPad|iPod/i.test(ua) ||
            (
                /Macintosh/i.test(ua) &&
                touchPoints > 1
            )
        ) {

            return "ios";

        }

        if (/Windows/i.test(ua)) {

            return "windows";

        }

        if (/Macintosh|Mac OS/i.test(ua)) {

            return "macos";

        }

        if (/CrOS/i.test(ua)) {

            return "chromeos";

        }

        if (/Linux/i.test(ua)) {

            return "linux";

        }

        return "unknown";

    }


    async function calculateDeviceSignal() {

        try {

            if (
                !window.crypto ||
                !window.crypto.subtle
            ) {

                return "";

            }

            const width = Number(
                window.screen.width
            );

            const height = Number(
                window.screen.height
            );

            const ratio = Number(
                window.devicePixelRatio
            );

            const platform = getDevicePlatform();

            if (
                !Number.isFinite(width) ||
                !Number.isFinite(height) ||
                !Number.isFinite(ratio) ||
                width <= 0 ||
                height <= 0 ||
                ratio <= 0 ||
                platform === "unknown"
            ) {

                return "";

            }

            const properties = {

                version: 1,

                platform: platform,

                screenShort: Math.min(
                    width,
                    height
                ),

                screenLong: Math.max(
                    width,
                    height
                ),

                pixelRatio: ratio.toFixed(2),

                touch: (
                    navigator.maxTouchPoints || 0
                ) > 0

            };

            const encoded = new TextEncoder().encode(
                JSON.stringify(properties)
            );

            const hashed = await window.crypto.subtle.digest(
                "SHA-256",
                encoded
            );

            return Array.from(
                new Uint8Array(hashed)
            ).map(

                byte => byte.toString(16).padStart(
                    2,
                    "0"
                )

            ).join("");

        } catch (error) {

            return "";

        }

    }


    calculateDeviceSignal().then(value => {

        deviceSignal = value;

    }).catch(() => {

        deviceSignal = "";

    });


    // =====================================================
    // GENERAL HELPERS
    // =====================================================

    const sleep = ms => new Promise(
        resolve => setTimeout(resolve, ms)
    );


    function jitter(maximum = 350) {

        return Math.floor(
            Math.random() * maximum
        );

    }


    function setStatus(message) {

        if (status.textContent !== message) {

            status.textContent = message;

        }

    }


    function isCurrent(run) {

        return run === generation;

    }


    function canScan(run) {

        return (

            isCurrent(run) &&

            stream !== null &&

            !completed &&

            !document.hidden

        );

    }


    function backoff(count, initial = 1000) {

        return Math.min(

            CONFIG.maximumBackoff,

            initial * Math.pow(

                2,

                Math.max(

                    0,

                    Math.min(count - 1, 10)

                )

            )

        ) + jitter();

    }


    // =====================================================
    // SAFE RETRY-AFTER HANDLING
    // =====================================================

    function retryAfter(response) {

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
    // PREVENT MANUAL FORM SUBMISSION
    // =====================================================

    form.addEventListener("submit", event => {

        event.preventDefault();

    });


    // =====================================================
    // RELEASE CAMERA RESOURCES
    // =====================================================

    function releaseStream(mediaStream) {

        if (!mediaStream) {

            return;

        }

        mediaStream.getTracks().forEach(track => {

            track.stop();

        });

    }


    function stopCamera() {

        generation++;

        if (controller) {

            controller.abort();

            controller = null;

        }

        releaseStream(stream);

        stream = null;

        video.pause();

        video.srcObject = null;

        video.hidden = true;

        stopButton.hidden = true;

        openCamera.disabled = completed;

        canvas.width = 1;

        canvas.height = 1;

        context = null;

    }


    function cancelReload() {

        if (reloadTimer !== null) {

            clearTimeout(reloadTimer);

            reloadTimer = null;

        }

    }


    // =====================================================
    // CAMERA ERROR MESSAGES
    // =====================================================

    function cameraError(error) {

        if (!window.isSecureContext) {

            return (
                "Camera access requires a secure "
                + "HTTPS connection."
            );

        }

        switch (error.name) {

            case "NotAllowedError":
            case "PermissionDeniedError":

                return (
                    "Camera permission denied. "
                    + "Please allow camera access."
                );


            case "NotFoundError":
            case "DevicesNotFoundError":

                return (
                    "No camera was found on this device."
                );


            case "NotReadableError":
            case "TrackStartError":

                return (
                    "Camera is unavailable or being "
                    + "used by another application."
                );


            case "OverconstrainedError":

                return (
                    "The requested camera settings "
                    + "are unavailable."
                );


            case "AbortError":

                return (
                    "Camera access was interrupted. "
                    + "Please try again."
                );


            default:

                return (
                    "Unable to open camera. "
                    + "Please try again."
                );

        }

    }


    // =====================================================
    // INITIALIZE NATIVE QR DETECTOR
    // =====================================================

    async function createDetector() {

        try {

            if (

                typeof window.BarcodeDetector
                !== "function"

            ) {

                return null;

            }

            const formats = await window
                .BarcodeDetector
                .getSupportedFormats();

            if (!formats.includes("qr_code")) {

                return null;

            }

            return new window.BarcodeDetector({

                formats: ["qr_code"]

            });

        } catch (error) {

            return null;

        }

    }


    // =====================================================
    // CHECK SOFTWARE QR DETECTOR
    // =====================================================

    function softwareDecoderAvailable() {

        return typeof window.jsQR === "function";

    }


    // =====================================================
    // TOKEN VALIDATION
    // =====================================================

    function validToken(token) {

        if (

            typeof token !== "string" ||

            token.length > CONFIG.maximumTokenLength

        ) {

            return false;

        }

        return /^Q[0-9]{1,19}\.[0-9]{1,12}\.[0-9a-f]{32}$/.test(

            token

        );

    }


    // =====================================================
    // OPTIMIZED CANVAS FRAME
    // =====================================================

    function drawFrame(size = CONFIG.frameSize) {

        const width = video.videoWidth;

        const height = video.videoHeight;

        if (

            !width ||

            !height ||

            video.readyState < 2

        ) {

            return null;

        }

        const scale = Math.min(

            1,

            size / Math.max(width, height)

        );

        const targetWidth = Math.max(

            1,

            Math.round(width * scale)

        );

        const targetHeight = Math.max(

            1,

            Math.round(height * scale)

        );

        if (canvas.width !== targetWidth) {

            canvas.width = targetWidth;

        }

        if (canvas.height !== targetHeight) {

            canvas.height = targetHeight;

        }

        if (!context) {

            context = canvas.getContext(

                "2d",

                {

                    alpha: false,

                    willReadFrequently: true

                }

            );

        }

        if (!context) {

            return null;

        }

        context.drawImage(

            video,

            0,

            0,

            targetWidth,

            targetHeight

        );

        return context;

    }


    // =====================================================
    // LOCAL QR DECODING USING JSQR
    // =====================================================

    function decodeWithJsQR(

        size = CONFIG.frameSize,

        tryInverted = false

    ) {

        if (!softwareDecoderAvailable()) {

            return "";

        }

        const frameContext = drawFrame(size);

        if (!frameContext) {

            return "";

        }

        const imageData = frameContext.getImageData(

            0,

            0,

            canvas.width,

            canvas.height

        );

        const result = window.jsQR(

            imageData.data,

            imageData.width,

            imageData.height,

            {

                inversionAttempts: tryInverted

                    ? "attemptBoth"

                    : "dontInvert"

            }

        );

        if (

            result &&

            validToken(result.data)

        ) {

            return result.data;

        }

        return "";

    }


    // =====================================================
    // CAPTURE JPEG FOR SERVER FALLBACK ONLY
    // =====================================================

    async function captureFrame(

        size = CONFIG.frameSize

    ) {

        if (!drawFrame(size)) {

            return null;

        }

        return await new Promise(resolve => {

            canvas.toBlob(

                resolve,

                "image/jpeg",

                CONFIG.jpegQuality

            );

        });

    }


    // =====================================================
    // SEND ATTENDANCE REQUEST
    // =====================================================

    async function submitScan(data) {

        if (deviceSignal) {

            data.set(
                "device_signal",
                deviceSignal
            );

        }


        const requestController = new AbortController();

        controller = requestController;

        const timeout = setTimeout(

            () => requestController.abort(),

            CONFIG.requestTimeout

        );

        try {

            const response = await fetch("/scan", {

                method: "POST",

                body: data,

                credentials: "same-origin",

                cache: "no-store",

                signal: requestController.signal

            });

            let result = {};

            const contentType = response.headers.get(

                "Content-Type"

            ) || "";

            if (contentType.includes("application/json")) {

                try {

                    result = await response.json();

                } catch (error) {

                    result = {};

                }

            }

            return {

                response,

                result

            };

        } finally {

            clearTimeout(timeout);

            if (controller === requestController) {

                controller = null;

            }

        }

    }


    // =====================================================
    // ATTENDANCE COMPLETED
    // =====================================================

    function finishAttendance(message) {

        if (completed) {

            return;

        }

        completed = true;

        cancelReload();

        stopCamera();

        setStatus(message);

        openCamera.disabled = true;

        reloadTimer = setTimeout(() => {

            reloadTimer = null;

            window.location.reload();

        }, CONFIG.successReloadDelay);

    }


    // =====================================================
    // STOP CAMERA BUTTON
    // =====================================================

    stopButton.addEventListener("click", () => {

        cancelReload();

        stopCamera();

        setStatus("Camera stopped.");

    });


    // =====================================================
    // MAIN SCAN LOOP
    // =====================================================

    async function scanLoop(run, detector) {

        let rejectionCount = 0;

        let busyCount = 0;

        let networkFailures = 0;

        let noCodeCount = 0;

        let localAttempts = 0;

        let softwareFailed = false;

        let lastSoftwareScan = -Infinity;

        let localSearchStarted = performance.now();

        let lastFallbackAt = -Infinity;

        let lastRejectedToken = "";

        let lastRejectedUntil = 0;

        let lastRejectedMessage = "";

        while (canScan(run)) {

            if (

                !video.videoWidth ||

                !video.videoHeight ||

                video.readyState < 2

            ) {

                await sleep(200);

                continue;

            }

            let detectedToken = "";

            let usingFallback = false;

            try {

                const csrfField = form.elements.namedItem(

                    "csrf"

                );

                if (!csrfField || !csrfField.value) {

                    stopCamera();

                    setStatus(

                        "Invalid session. Please refresh the page."

                    );

                    return;

                }

                localAttempts++;


                // ==========================================
                // LEVEL 1 — NATIVE QR SCANNING
                // ==========================================

                if (detector) {

                    try {

                        const codes = await detector.detect(

                            video

                        );

                        if (!canScan(run)) {

                            return;

                        }

                        const qr = Array.isArray(codes)

                            ? codes.find(code =>

                                validToken(code.rawValue)

                            )

                            : null;

                        if (qr) {

                            detectedToken = qr.rawValue;

                        }

                    } catch (error) {

                        // Native decoder is unavailable
                        // or has failed. Use jsQR.

                        detector = null;

                    }

                }


                // ==========================================
                // LEVEL 2 — LOCAL JSQR DECODING
                // ==========================================

                const hasSoftwareDecoder = (

                    !softwareFailed &&

                    softwareDecoderAvailable()

                );

                if (

                    !detectedToken &&

                    hasSoftwareDecoder

                ) {

                    const now = performance.now();

                    const softwareInterval = detector

                        ? 500

                        : CONFIG.softwareScanInterval;

                    if (

                        now - lastSoftwareScan

                        >= softwareInterval

                    ) {

                        lastSoftwareScan = now;

                        try {

                            const highResolution = (

                                localAttempts % 4 === 0

                            );

                            const frameSize = highResolution

                                ? CONFIG.highFrameSize

                                : CONFIG.frameSize;

                            const tryInverted = (

                                localAttempts % 8 === 0

                            );

                            detectedToken = decodeWithJsQR(

                                frameSize,

                                tryInverted

                            );

                        } catch (error) {

                            // Avoid repeatedly running a
                            // failing software decoder.

                            softwareFailed = true;

                        }

                    }

                }

                if (!canScan(run)) {

                    return;

                }


                // ==========================================
                // PREPARE SECURE ATTENDANCE REQUEST
                // ==========================================

                const data = new FormData();

                data.append(

                    "csrf",

                    csrfField.value

                );


                // ==========================================
                // FAST PATH — SEND TOKEN ONLY
                // ==========================================

                if (detectedToken) {

                    localSearchStarted = performance.now();

                    if (

                        detectedToken === lastRejectedToken &&

                        performance.now() < lastRejectedUntil

                    ) {

                        setStatus(

                            lastRejectedMessage ||

                            "Point your camera at the QR code."

                        );

                        await sleep(

                            CONFIG.nativeScanInterval

                        );

                        continue;

                    }

                    data.append(

                        "token",

                        detectedToken

                    );

                } else {

                    // ======================================
                    // LEVEL 3 — SERVER-SIDE FALLBACK
                    // ======================================

                    const now = performance.now();

                    const localDecoderAvailable = (

                        detector !== null ||

                        (

                            !softwareFailed &&

                            softwareDecoderAvailable()

                        )

                    );

                    const searchedLongEnough = (

                        now - localSearchStarted

                        >= CONFIG.fallbackEscalationDelay

                    );

                    const minimumInterval = localDecoderAvailable

                        ? CONFIG.fallbackMinimumInterval

                        : CONFIG.fallbackScanInterval;

                    const fallbackAllowed = (

                        (

                            !localDecoderAvailable ||

                            searchedLongEnough

                        ) &&

                        now - lastFallbackAt >= minimumInterval

                    );

                    if (!fallbackAllowed) {

                        setStatus(

                            "Point your camera at the QR code."

                        );

                        await sleep(

                            detector

                                ? CONFIG.nativeScanInterval

                                : CONFIG.softwareScanInterval

                        );

                        continue;

                    }

                    lastFallbackAt = now;

                    usingFallback = true;

                    const frameSize = (

                        noCodeCount > 0 &&

                        noCodeCount % 4 === 0

                    )

                        ? CONFIG.highFrameSize

                        : CONFIG.frameSize;

                    const blob = await captureFrame(

                        frameSize

                    );

                    if (!canScan(run)) {

                        return;

                    }

                    if (

                        !blob ||

                        blob.size === 0 ||

                        blob.size > CONFIG.maximumFrameBytes

                    ) {

                        await sleep(500);

                        continue;

                    }

                    data.append(

                        "image",

                        blob,

                        "camera.jpg"

                    );

                }

                if (!canScan(run)) {

                    return;

                }


                // ==========================================
                // SEND A SINGLE REQUEST
                // ==========================================

                const {

                    response,

                    result

                } = await submitScan(data);

                if (!isCurrent(run)) {

                    return;

                }

                const message = (

                    result &&

                    typeof result.message === "string"

                )

                    ? result.message

                    : "";


                // ==========================================
                // INVALID USER SESSION
                // ==========================================

                if (

                    response.status === 401 ||

                    response.status === 403 ||

                    response.redirected

                ) {

                    stopCamera();

                    setStatus(

                        "Your session is invalid or has "
                        + "expired. Please refresh and sign in again."

                    );

                    return;

                }


                // ==========================================
                // SUCCESS
                // ==========================================

                if (response.ok && message) {

                    finishAttendance(message);

                    return;

                }


                // ==========================================
                // ALREADY RECORDED
                // ==========================================

                if (

                    (

                        response.status === 400 ||

                        response.status === 409

                    ) &&

                    /^Attendance already recorded\.?$/i.test(

                        message.trim()

                    )

                ) {

                    finishAttendance(

                        "Attendance already recorded."

                    );

                    return;

                }


                // ==========================================
                // SERVER BUSY OR RATE LIMITED
                // ==========================================

                if (

                    response.status === 503 ||

                    response.status === 429

                ) {

                    busyCount++;

                    networkFailures = 0;

                    setStatus(

                        "Server busy. Retrying..."

                    );

                    const serverDelay = retryAfter(

                        response

                    );

                    const delay = Math.min(

                        CONFIG.maximumRetryAfter,

                        Math.max(

                            serverDelay,

                            backoff(busyCount)

                        ) + jitter(500)

                    );

                    await sleep(delay);

                    continue;

                }


                // ==========================================
                // NO READABLE QR
                // ==========================================

                if (response.status === 422) {

                    noCodeCount++;

                    busyCount = 0;

                    networkFailures = 0;

                    rejectionCount = 0;

                    setStatus(

                        "Point your camera at the QR code."

                    );

                    const delay = Math.min(

                        2000,

                        CONFIG.fallbackScanInterval +

                        noCodeCount * 100

                    );

                    await sleep(

                        delay + jitter(250)

                    );

                    continue;

                }


                // ==========================================
                // INVALID OR EXPIRED QR
                // ==========================================

                if (

                    response.status === 400 ||

                    response.status === 409

                ) {

                    rejectionCount++;

                    busyCount = 0;

                    networkFailures = 0;

                    noCodeCount = 0;

                    const delay = backoff(

                        rejectionCount

                    );

                    if (detectedToken) {

                        lastRejectedToken = detectedToken;

                        lastRejectedUntil = (

                            performance.now() + delay

                        );

                        lastRejectedMessage = (

                            message ||

                            "Unable to record attendance."

                        );

                    }

                    setStatus(

                        message ||

                        "Unable to record attendance. "
                        + "Please scan again."

                    );

                    await sleep(delay);

                    continue;

                }


                // ==========================================
                // REQUEST TOO LARGE
                // ==========================================

                if (response.status === 413) {

                    rejectionCount++;

                    setStatus(

                        "Unable to process camera frame. "
                        + "Retrying..."

                    );

                    if (usingFallback) {

                        noCodeCount = 0;

                    }

                    await sleep(

                        backoff(rejectionCount)

                    );

                    continue;

                }


                // ==========================================
                // OTHER SERVER ERRORS
                // ==========================================

                networkFailures++;

                setStatus(

                    "Unable to contact server. Retrying..."

                );

                await sleep(

                    backoff(networkFailures)

                );

            } catch (error) {

                if (!canScan(run)) {

                    return;

                }

                networkFailures++;

                setStatus(

                    "Connection interrupted. Retrying..."

                );

                await sleep(

                    backoff(networkFailures)

                );

            }

        }

    }


    // =====================================================
    // OPEN CAMERA
    // =====================================================

    openCamera.addEventListener("click", async () => {

        if (

            completed ||

            openCamera.disabled

        ) {

            return;

        }

        if (

            !window.isSecureContext ||

            !navigator.mediaDevices ||

            !navigator.mediaDevices.getUserMedia

        ) {

            setStatus(

                "Camera access requires a supported "
                + "browser and HTTPS."

            );

            return;

        }

        cancelReload();

        const run = ++generation;

        openCamera.disabled = true;

        stopButton.hidden = false;

        setStatus("Opening camera...");

        try {

            const acquired = await navigator
                .mediaDevices
                .getUserMedia({

                    video: {

                        facingMode: {

                            ideal: "environment"

                        },

                        width: {

                            ideal: 1280

                        },

                        height: {

                            ideal: 720

                        },

                        frameRate: {

                            ideal: 24,

                            max: 30

                        }

                    },

                    audio: false

                });


            // Camera permission may have completed
            // after the user stopped the scanner.

            if (

                !isCurrent(run) ||

                document.hidden

            ) {

                releaseStream(acquired);

                if (isCurrent(run)) {

                    stopCamera();

                }

                return;

            }

            stream = acquired;

            video.srcObject = stream;

            video.muted = true;

            video.playsInline = true;

            video.hidden = false;

            stopButton.hidden = false;


            // ==========================================
            // HANDLE CAMERA DISCONNECTION
            // ==========================================

            stream.getVideoTracks().forEach(track => {

                track.addEventListener("ended", () => {

                    if (isCurrent(run)) {

                        stopCamera();

                        setStatus(

                            "Camera disconnected. "
                            + "Please open it again."

                        );

                    }

                }, {

                    once: true

                });

            });

            await video.play();

            if (!canScan(run)) {

                return;

            }

            const detector = await createDetector();

            if (!canScan(run)) {

                return;

            }

            setStatus(

                "Point your camera at the QR code."

            );


            // Small randomized delay only when falling
            // back to server-side image decoding.

            if (

                !detector &&

                !softwareDecoderAvailable()

            ) {

                await sleep(jitter(600));

            }

            if (!canScan(run)) {

                return;

            }

            await scanLoop(

                run,

                detector

            );

        } catch (error) {

            if (isCurrent(run)) {

                stopCamera();

                setStatus(

                    cameraError(error)

                );

            }

        }

    });


    // =====================================================
    // PAGE CLEANUP
    // =====================================================

    window.addEventListener("pagehide", () => {

        cancelReload();

        stopCamera();

    });


    // =====================================================
    // RESTORE PAGE FROM BROWSER CACHE
    // =====================================================

    window.addEventListener("pageshow", event => {

        if (event.persisted && completed) {

            window.location.reload();

        }

    });


    // =====================================================
    // RELEASE CAMERA WHEN PAGE IS HIDDEN
    // =====================================================

    document.addEventListener(

        "visibilitychange",

        () => {

            if (

                document.hidden &&

                !completed &&

                (

                    stream ||

                    openCamera.disabled

                )

            ) {

                stopCamera();

                setStatus(

                    "Camera stopped. Open camera to continue."

                );

            }

        }

    );

})();