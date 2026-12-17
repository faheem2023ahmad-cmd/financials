"use strict";

const el = id => document.getElementById(id);
let credentials = null;
let pending = false;
const stages = {
    login: ["Sign in", "Access your portfolio and review history."],
    register: ["Create an account", "Verify your email to open your workspace."],
    verify: ["Verify your email", "Enter the code sent to your email. If you haven’t requested one, click Send a new code."],
    change_password: ["Set your password", "Replace your temporary password to open your workspace."],
};

function show(stage) {
    for (const id of Object.keys(stages)) el(id).hidden = id !== stage;
    el("auth-title").textContent = stages[stage][0];
    el("auth-intro").textContent = stages[stage][1];
    el("auth-status").textContent = "";
    for (const id of ["login", "register"]) el("show-" + id).setAttribute("aria-pressed", String(stage === id));
    if (stage === "login" || stage === "register") credentials = null;
    el(stage).querySelector("input").focus();
}

async function submit(path, body, button) {
    if (pending) return;
    pending = true;
    for (const control of document.querySelectorAll("button")) control.disabled = true;
    el("auth-status").textContent = "Please wait…";
    try {
        const response = await fetch("/api/auth/" + path, {
            method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
        });
        if (!response.headers.get("content-type")?.includes("application/json")) {
            throw Error("Account service unavailable (HTTP " + response.status + "). Please try again.");
        }
        const result = await response.json();
        if (!response.ok) throw Error(typeof result.detail === "string" ? result.detail : "Check your details and try again.");
        if (result.next === "workspace") {
            credentials = null;
            window.location.replace("/");
            return;
        }
        show(result.next);
        if (path === "resend" || path === "register") el("auth-status").textContent = "Verification code sent.";
    } catch (error) {
        el("auth-status").textContent = error.message;
        button.focus();
    } finally {
        pending = false;
        for (const control of document.querySelectorAll("button")) control.disabled = false;
    }
}

for (const id of Object.keys(stages)) {
    el(id).addEventListener("submit", event => {
        event.preventDefault();
        if (pending) return;
        const form = event.currentTarget;
        const values = Object.fromEntries(new FormData(form));
        if (id === "login") credentials = values;
        if (id === "register") credentials = {identity: values.email, password: values.password};
        const path = id === "change_password" ? "password" : id;
        const body = id === "verify" || id === "change_password" ? {...credentials, ...values} : values;
        void submit(path, body, form.querySelector("button"));
        if (id === "login" || id === "register") form.elements.password.value = "";
    });
}
el("show-login").addEventListener("click", () => show("login"));
el("show-register").addEventListener("click", () => show("register"));
el("resend-code").addEventListener("click", event => void submit("resend", credentials, event.currentTarget));
