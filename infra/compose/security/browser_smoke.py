"""Network-free sandbox attestation, run only in the isolated browser image."""

from pathlib import Path

from scrapling.fetchers import DynamicSession


def main() -> None:
    status = dict(
        line.split(":", 1)
        for line in Path("/proc/self/status").read_text().splitlines()
        if ":" in line
    )
    if (
        int(status["CapEff"].strip(), 16) != 0
        or status["NoNewPrivs"].strip() != "1"
        or status["Seccomp"].strip() != "2"
    ):
        raise RuntimeError("container security boundary missing")
    with DynamicSession(
        headless=True, google_search=False, retries=1, timeout=5000,
        additional_args={
            "chromium_sandbox": True,
            "service_workers": "block",
            "ignore_https_errors": False,
            "accept_downloads": False,
        },
    ) as session:
        context = session.context
        if context is None:
            raise RuntimeError("browser context unavailable")
        page = context.new_page()
        page.goto("chrome://sandbox", timeout=5000)
        lines = {" ".join(line.split()) for line in page.locator("body").inner_text(timeout=5000).splitlines()}
        required = {
            "Layer 1 Sandbox Namespace",
            "PID namespaces Yes",
            "Network namespaces Yes",
            "Seccomp-BPF sandbox Yes",
            "Seccomp-BPF sandbox supports TSYNC Yes",
        }
        if not required <= lines:
            raise RuntimeError("Chromium sandbox attestation failed")
        page.close()
    print("Chromium namespace and seccomp-BPF sandbox verified")


if __name__ == "__main__":
    main()
