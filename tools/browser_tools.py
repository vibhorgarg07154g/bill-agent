"""
Playwright-based browser tools for rendering web pages as PDFs
and logging into vendor portals to download invoices.
"""

import asyncio
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def _run_async(coro):
    """Run an async coroutine from sync code."""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(asyncio.run, coro)
                return future.result()
        else:
            return loop.run_until_complete(coro)
    except RuntimeError:
        return asyncio.run(coro)


async def _fetch_url_as_pdf_async(url: str, output_path: str) -> str:
    from playwright.async_api import async_playwright

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.goto(url, wait_until="networkidle", timeout=60000)
            await page.wait_for_timeout(2000)
            await page.pdf(path=output_path, format="A4", print_background=True)
            logger.info("Saved URL as PDF: %s -> %s", url, output_path)
        finally:
            await browser.close()

    return output_path


def fetch_url_as_pdf(url: str, output_path: str) -> str:
    """
    Render a URL to PDF using headless Chromium.
    Waits for networkidle + extra 2000ms. Returns output_path.
    """
    return _run_async(_fetch_url_as_pdf_async(url, output_path))


async def _fetch_portal_with_login_async(
    url: str, output_path: str, vendor_config: dict
) -> str:
    from playwright.async_api import async_playwright

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)

    login_url = vendor_config.get("login_url", url)
    username = vendor_config.get("username", "")
    password = vendor_config.get("password", "")
    username_selector = vendor_config.get("username_selector", "#email")
    password_selector = vendor_config.get("password_selector", "#password")
    submit_selector = vendor_config.get("submit_selector", "button[type=submit]")
    download_selector = vendor_config.get("download_selector", "")
    wait_ms = vendor_config.get("wait_after_login_ms", 2000)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(accept_downloads=True)
        try:
            page = await context.new_page()

            # Navigate to login page
            await page.goto(login_url, wait_until="networkidle", timeout=60000)

            # Fill credentials
            await page.fill(username_selector, username)
            await page.fill(password_selector, password)
            await page.click(submit_selector)

            # Wait after login
            await page.wait_for_timeout(wait_ms)

            # Navigate to target URL if different from login
            if url and url != login_url:
                await page.goto(url, wait_until="networkidle", timeout=60000)
                await page.wait_for_timeout(1000)

            # Try download via selector
            if download_selector:
                try:
                    async with page.expect_download(timeout=15000) as dl_info:
                        await page.click(download_selector)
                    download = await dl_info.value
                    await download.save_as(output_path)
                    logger.info(
                        "Downloaded file via selector %s -> %s",
                        download_selector,
                        output_path,
                    )
                    return output_path
                except Exception as e:
                    logger.warning(
                        "Download via selector failed (%s), falling back to PDF: %s",
                        download_selector,
                        e,
                    )

            # Fall back to page.pdf()
            await page.pdf(path=output_path, format="A4", print_background=True)
            logger.info("Saved portal page as PDF: %s", output_path)

        finally:
            await context.close()
            await browser.close()

    return output_path


def fetch_portal_with_login(
    url: str, output_path: str, vendor_config: dict
) -> str:
    """
    Log into a vendor portal and download an invoice or render page as PDF.
    vendor_config should contain login_url, username, password, selectors, etc.
    """
    return _run_async(_fetch_portal_with_login_async(url, output_path, vendor_config))
