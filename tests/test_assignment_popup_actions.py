import asyncio
from types import SimpleNamespace

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from ats_onebss.browser import OneBSSClient


POPUP_FIXTURE = """
<!doctype html>
<meta charset="utf-8">
<style>
  html, body { margin: 0; width: 100%; height: 100%; overflow: hidden; }
  #assignment { position: fixed; top: 720px; left: 12px; width: 340px; }
  .overlay-common { display: none; position: fixed; inset: 0; z-index: 1000; background: #8888; }
  .overlay-common.show { display: block; }
  #confirmation { display: none; position: fixed; top: 80px; left: 80px; z-index: 2000; }
</style>
<div class="overlay-common"></div>
<section id="stale" role="dialog" style="display:none">
  <h2>Giao phiếu nhân viên</h2>
  <a href="#">Ghi lại</a>
</section>
<section id="assignment" role="dialog">
  <h2>Giao phiếu nhân viên</h2>
  <a id="decoy-save" href="#">Không Ghi lại</a>
  <a id="save" href="#">Ghi lại</a>
  <a id="decoy-sms" href="#">Không Gửi SMS</a>
  <a id="sms" href="#">Gửi SMS</a>
</section>
<div id="confirmation" class="el-message-box__wrapper">
  Bạn có chắc chắn gửi SMS <button id="confirm">OK</button>
</div>
<script>
  window.events = [];
  window.renderCount = 0;
  const overlay = document.querySelector('.overlay-common');
  const confirmation = document.querySelector('#confirmation');
  document.querySelector('#save').addEventListener('click', event => {
    event.preventDefault();
    window.events.push('save');
    overlay.classList.add('show');
    setTimeout(() => {
      const replacement = document.createElement('section');
      replacement.id = 'assignment';
      replacement.setAttribute('role', 'dialog');
      replacement.innerHTML = '<h2>Giao phiếu nhân viên</h2>' +
        '<a id="decoy-save" href="#">Không Ghi lại</a> ' +
        '<a id="save" href="#">Ghi lại</a> ' +
        '<a id="decoy-sms" href="#">Không Gửi SMS</a> ' +
        '<a id="sms" href="#">Gửi SMS</a>';
      document.querySelector('#assignment').replaceWith(replacement);
      window.renderCount += 1;
      replacement.querySelector('#save').addEventListener('click', e => e.preventDefault());
      replacement.querySelector('#sms').addEventListener('click', e => {
        e.preventDefault();
        window.events.push('sms');
        confirmation.style.display = 'block';
      });
      setTimeout(() => overlay.classList.remove('show'), 180);
    }, 100);
  });
  document.querySelector('#sms').addEventListener('click', event => {
    event.preventDefault();
    window.events.push('sms');
    confirmation.style.display = 'block';
  });
  document.querySelector('#confirm').addEventListener('click', () => {
    window.events.push('confirm');
    confirmation.style.display = 'none';
  });
  overlay.classList.add('show');
  setTimeout(() => overlay.classList.remove('show'), 120);
</script>
"""


def test_save_and_sms_popup_actions_survive_offscreen_overlay_and_rerender():
    async def run():
        async with async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch(headless=True)
            except PlaywrightError as error:
                pytest.skip(f"Chromium chưa được cài: {error}")
            try:
                page = await browser.new_page(viewport={"width": 800, "height": 600})
                await page.route("**/*", lambda route: route.abort())
                await page.set_content(POPUP_FIXTURE)
                initial_top = await page.locator("#save").evaluate(
                    "element => element.getBoundingClientRect().top"
                )
                assert initial_top > 600

                client = object.__new__(OneBSSClient)
                client.page = page
                client.session = SimpleNamespace(
                    config=SimpleNamespace(timeout_ms=5_000)
                )
                await client._save_and_send_sms(page.locator("#assignment"))

                assert await page.evaluate("window.events") == [
                    "save", "sms", "confirm",
                ]
                assert await page.evaluate("window.renderCount") == 1
                assert await page.locator("#confirmation").is_hidden()
                assert await page.locator(".overlay-common").evaluate(
                    "element => !element.classList.contains('show')"
                )
            finally:
                await browser.close()

    asyncio.run(run())
