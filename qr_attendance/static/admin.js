"use strict";

(() => {

    // ==========================================
    // CREATE ACCOUNT
    // ==========================================

    const createAccount =
        document.getElementById("create-account");

    if (createAccount) {

        const role =
            createAccount.elements.namedItem("role");

        if (role) {

            function syncStudentFields() {

                const isStudent =
                    role.value === "student";

                const fields =
                    createAccount.querySelectorAll(
                        ".student-field"
                    );

                fields.forEach(field => {

                    field.hidden = !isStudent;

                    field.querySelectorAll(

                        "input, select, textarea"

                    ).forEach(input => {

                        input.disabled = !isStudent;

                        input.required = isStudent;

                        if (!isStudent) {

                            input.setCustomValidity("");

                        }

                    });

                });

            }

            role.addEventListener(

                "change",

                syncStudentFields

            );

            syncStudentFields();

        }

    }


    // ==========================================
    // GROUP VALIDATION
    // ==========================================

    function normalizeGroup(value) {

        const group = String(

            value || ""

        ).trim().toUpperCase();

        if (

            !/^G?[1-9][0-9]{0,2}-[1-9][0-9]{0,2}$/.test(

                group

            )

        ) {

            return null;

        }

        return "G" + group.replace(/^G/, "");

    }


    // ==========================================
    // CREATE AND EDIT STUDENT GROUPS
    // ==========================================

    document.querySelectorAll(

        'input[name="group"]'

    ).forEach(input => {

        input.addEventListener("input", () => {

            input.setCustomValidity("");

            input.value = input.value.toUpperCase();

        });


        input.addEventListener("blur", () => {

            if (

                input.disabled ||

                !input.value.trim()

            ) {

                input.setCustomValidity("");

                return;

            }

            const group = normalizeGroup(

                input.value

            );

            if (group === null) {

                input.setCustomValidity(

                    "Enter a valid group, such as G1-2 or G2-1."

                );

                return;

            }

            input.value = group;

            input.setCustomValidity("");

        });


        if (input.form) {

            input.form.addEventListener(

                "submit",

                event => {

                    if (input.disabled) {

                        return;

                    }

                    const group = normalizeGroup(

                        input.value

                    );

                    if (group === null) {

                        event.preventDefault();

                        input.setCustomValidity(

                            "Enter a valid group, such as G1-2 or G2-1."

                        );

                        input.reportValidity();

                        return;

                    }

                    input.value = group;

                    input.setCustomValidity("");

                }

            );

        }

    });


    // ==========================================
    // USER MANAGEMENT FILTERS
    // ==========================================

    const roleFilter =

        document.getElementById("role-filter");

    const groupFilter =

        document.getElementById("group-filter");


    if (roleFilter && groupFilter) {

        function syncFilters() {

            const allowGroup =

                roleFilter.value === "" ||

                roleFilter.value === "student";

            if (!allowGroup) {

                groupFilter.value = "";

            }

            groupFilter.disabled = !allowGroup;

        }


        roleFilter.addEventListener(

            "change",

            syncFilters

        );


        groupFilter.addEventListener(

            "change",

            () => {

                if (groupFilter.value) {

                    roleFilter.value = "student";

                }

                syncFilters();

            }

        );

        syncFilters();

    }


    // ==========================================
    // ACCOUNT EDITING
    // ==========================================

    const editAccounts =

        document.querySelectorAll(".edit-account");


    editAccounts.forEach(details => {

        details.addEventListener("toggle", () => {

            if (!details.open) {

                return;

            }

            // Keep one account editor open at a time.

            editAccounts.forEach(other => {

                if (

                    other !== details &&

                    other.open

                ) {

                    other.open = false;

                }

            });

        });

    });

})();