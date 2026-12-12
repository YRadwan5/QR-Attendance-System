"use strict";

if (
    window.location.hostname.toLowerCase()
        === "yradwan.pythonanywhere.com"
    && window.location.protocol === "http:"
) {
    window.location.replace(
        "https://yradwan.pythonanywhere.com"
        + window.location.pathname
        + window.location.search
        + window.location.hash
    );
}


(() => {

    // ==========================================
    // FORM SUBMISSION PROTECTION
    // ==========================================

    const submittingForms = new Set();


    document.addEventListener("submit", event => {

        const form = event.target;

        if (!(form instanceof HTMLFormElement)) {

            return;

        }

        if (event.defaultPrevented) {

            return;

        }


        // ======================================
        // IGNORE CAMERA SCANNER
        // ======================================

        if (form.id === "scan") {

            return;

        }


        // ======================================
        // PREVENT DUPLICATE SUBMISSIONS
        // ======================================

        if (submittingForms.has(form)) {

            event.preventDefault();

            return;

        }


        // ======================================
        // CONFIRM SENSITIVE OPERATIONS
        // ======================================

        const message = form.dataset.confirm;

        if (message) {

            const confirmed = window.confirm(
                message
            );

            if (!confirmed) {

                event.preventDefault();

                return;

            }

        }


        // ======================================
        // PROTECT POST REQUESTS ONLY
        // ======================================

        const method = (
            form.method || "get"
        ).toLowerCase();

        if (method !== "post") {

            return;

        }

        submittingForms.add(form);

        const button = event.submitter;


        // ======================================
        // SHOW PROCESSING STATE
        // ======================================

        setTimeout(() => {

            if (event.defaultPrevented) {

                submittingForms.delete(form);

                return;

            }

            if (button) {

                button.disabled = true;

                button.setAttribute(
                    "aria-busy",
                    "true"
                );

            }

        }, 0);

    });


    // ==========================================
    // RESTORE FORMS AFTER BROWSER BACK
    // ==========================================

    window.addEventListener("pageshow", () => {

        submittingForms.clear();

        document.querySelectorAll(

            '[aria-busy="true"]'

        ).forEach(button => {

            button.disabled = false;

            button.removeAttribute(
                "aria-busy"
            );

        });

    });

})();