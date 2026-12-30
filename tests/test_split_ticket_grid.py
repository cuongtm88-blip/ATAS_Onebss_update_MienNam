import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ats_onebss import browser as onebss
from ats_onebss.models import Ticket

GRID = """
<div class="overlay-common"></div>
<div id="grid" class="e-grid"><div class="e-gridheader">
<span class="e-headertext">Mã giao dịch bán</span>
<span class="e-headertext">Mã thuê bao bán</span>
<span class="e-headertext">Loại hình</span>
<span class="e-headertext">Tên thuê bao</span>
<span class="e-headertext">Dịch vụ</span>
</div><div class="e-gridcontent">
<table><tbody id="fixed"></tbody></table><table><tbody id="data"></tbody></table>
</div></div>
<script>
const choices = [true, false, false], calls = [];
const grid = document.querySelector('#grid');
const overlay = document.querySelector('.overlay-common');
const cell = (value, label) => '<td aria-label="' + value + ' column header ' +
    label + '">' + value + '</td>';
grid.ej2_instances = {
    selectRows() {}, clearRowSelection() {}, getSelectedRowIndexes() {return [1, 2];}
};
function render() {
    document.querySelector('#data').innerHTML = choices.map((_, i) =>
        '<tr class="e-row" data-rowindex="' + i + '">' +
        cell('GD', 'Mã giao dịch bán') + cell('TB-' + i, 'Mã thuê bao bán') +
        cell('Thuê bao ' + i, 'Tên thuê bao') + '<td>30/12/2026 07:57:51</td>' +
        cell('Fiber', 'Dịch vụ') + '</tr>').join('');
    document.querySelector('#fixed').innerHTML = choices.map((_, i) =>
        '<tr class="e-row" data-rowindex="' + i +
        '"><td class="column-check-selected"><span></span></td></tr>').reverse().join('');
    document.querySelectorAll('#fixed span').forEach(host => {
        const i = Number(host.closest('tr').dataset.rowindex);
        const root = host.attachShadow({mode: 'open'});
        root.innerHTML = '<input type="checkbox" aria-checked="' + choices[i] + '">';
        const input = root.querySelector('input');
        input.checked = choices[i];
        input.onclick = event => {
            if (!event.isTrusted || overlay.classList.contains('show')) {
                event.preventDefault();
                return;
            }
            choices[i] = input.checked;
            calls.push(i);
            overlay.classList.add('show');
            overlay.textContent = 'Đang nạp';
            setTimeout(() => {
                render();
                overlay.classList.remove('show');
                overlay.textContent = '';
            }, 350);
        };
    });
}
render();
</script>
"""


def run_in_chromium(scenario):
    from playwright.async_api import async_playwright

    async def run():
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content(GRID)
                await scenario(page, page.locator("#grid"))
            finally:
                await browser.close()

    asyncio.run(run())


def test_column_label_does_not_turn_date_into_subscriber_name():
    async def scenario(page, grid):
        client = onebss.OneBSSClient(SimpleNamespace())
        client.page = page
        client._main_grid = AsyncMock(return_value=grid)
        tickets = await client.visible_tickets(refresh=False)
        assert [(t.subscriber_id, t.subscriber_name) for t in tickets] == [
            (f"TB-{i}", f"Thuê bao {i}") for i in range(3)
        ]

    run_in_chromium(scenario)


def test_shadow_checkboxes_use_ticket_pairs_and_survive_rerender():
    async def scenario(page, grid):
        first, second = [Ticket("GD", f"TB-{i}", "Fiber") for i in (1, 2)]
        await onebss._set_grid_row_selection(grid, [first, second])
        assert await page.evaluate("choices") == [False, True, True]
        assert await page.evaluate("calls") == [0, 1, 2]
        await onebss._set_grid_row_selection(grid, [first, second])
        assert await page.evaluate("calls") == [0, 1, 2]
        await onebss._set_grid_row_selection(grid, [first])
        assert await page.evaluate("choices") == [False, True, False]
        assert await page.evaluate("calls") == [0, 1, 2, 2]

    run_in_chromium(scenario)


def test_wrong_popup_batch_blocks_assignment():
    async def scenario(page, grid):
        await page.evaluate("""() => {
            document.body.insertAdjacentHTML('beforeend',
                '<div id="dialog"><div class="e-grid"></div></div>');
            document.querySelector('#dialog .e-grid').innerHTML = grid.innerHTML;
            document.querySelectorAll('#dialog tr.e-row:not([data-rowindex="0"])')
                .forEach(row => row.remove());
        }""")
        ticket = Ticket("GD", "TB-1", "Fiber")
        await onebss._verify_popup_tickets(
            page.locator("#dialog"), [Ticket("GD", "TB-0", "Fiber")]
        )
        with pytest.raises(onebss.AssignmentPopupError, match="không khớp"):
            await onebss._verify_popup_tickets(page.locator("#dialog"), [ticket])

    run_in_chromium(scenario)


def test_ticket_row_requires_both_sale_codes():
    async def scenario(page, grid):
        client = onebss.OneBSSClient(SimpleNamespace())
        client._main_grid = AsyncMock(return_value=grid)
        row = await client._ticket_row(Ticket("GD", "TB-2", "Fiber"))
        assert "TB-2" in await row.inner_text()
        for transaction, subscriber in [("GD-extra", "TB-2"), ("GD", "TB")]:
            with pytest.raises(RuntimeError, match="Không xác định"):
                await client._ticket_row(Ticket(transaction, subscriber, "Fiber"))

    run_in_chromium(scenario)


def test_assign_stops_before_employee_or_save_when_popup_returns_wrong_pair(monkeypatch):
    async def scenario(page, grid):
        await page.evaluate("""() => {
            document.body.insertAdjacentHTML('beforeend',
                '<div id="frmGiaoViecVIP"><div class="list-actions-top">' +
                '<a>Giao việc</a></div></div><div id="dialog" hidden>' +
                '<div class="e-grid"></div></div>');
            const dialog = document.querySelector('#dialog');
            document.querySelector('.list-actions-top a').onclick = () => {
                dialog.hidden = false;
                dialog.firstElementChild.innerHTML = grid.innerHTML;
                dialog.querySelectorAll('tr.e-row:not([data-rowindex="0"])')
                    .forEach(row => row.remove());
            };
        }""")
        dialog = page.locator("#dialog")
        employee_grid = SimpleNamespace(locator=AsyncMock())
        monkeypatch.setattr(
            onebss, "_visible_employee_grid", AsyncMock(return_value=(dialog, employee_grid))
        )
        action = AsyncMock()
        monkeypatch.setattr(onebss, "_click_dialog_action", action)
        client = onebss.OneBSSClient(SimpleNamespace(config=SimpleNamespace(timeout_ms=2000)))
        client.page = page
        client._main_grid = AsyncMock(return_value=grid)
        client._activate_ticket_detail = AsyncMock(return_value=None)
        assignment = onebss.Assignment(Ticket("GD", "TB-1", "Fiber"), ("An",), 1, 1)

        with pytest.raises(onebss.AssignmentPopupError, match="không khớp"):
            await client._assign_once([assignment])

        assert await dialog.is_visible()
        employee_grid.locator.assert_not_called()
        action.assert_not_awaited()

    run_in_chromium(scenario)


@pytest.mark.parametrize("duplicate_transaction", [False, True])
def test_detail_form_without_sale_subscriber_field_requires_unique_identity(duplicate_transaction):
    async def scenario(page, grid):
        await page.evaluate("""duplicate => {
            const form = document.createElement('div');
            form.id = 'frmGiaoViecVIP';
            document.body.append(form);
            form.append(grid);
            form.insertAdjacentHTML('beforeend', `
                <div><label for="sale">Mã giao dịch bán *</label><input id="sale"></div>
                <div><label for="subscriber">Tên thuê bao</label><input id="subscriber"></div>
                <div><label for="customer">Tên khách hàng</label><input id="customer"></div>
                <div><label for="construction">Mã TB thi công</label>
                    <input id="construction" value="MÃ-THI-CÔNG"></div>
            `);
            document.querySelectorAll('#data tr').forEach((row, index) => {
                const name = row.querySelector('[aria-label$="column header Tên thuê bao"]');
                name.textContent = '';
                const transaction = row.querySelector('[aria-label$="column header Mã giao dịch bán"]');
                if (!duplicate && index !== 1) transaction.textContent = 'GD-' + index;
                transaction.classList.add('e-rowcell');
                row.onclick = () => {
                    document.querySelector('#sale').value = transaction.textContent;
                    document.querySelector('#subscriber').value = 'Thuê bao ' + index;
                    document.querySelector('#customer').value = 'Khách hàng ' + index;
                };
            });
        }""", duplicate_transaction)
        client = onebss.OneBSSClient(SimpleNamespace())
        client.page = page
        client._main_grid = AsyncMock(return_value=grid)
        ticket = Ticket("GD", "TB-1", "Fiber")
        row = await client._ticket_row(ticket)
        await row.click()
        assert await client._detail_value("Mã TB bán") == ""
        assert await client._wait_for_ticket_detail(ticket) is not duplicate_transaction
        if not duplicate_transaction:
            project = onebss.ProjectRule(
                name="Dự án thử", contains="Khách hàng 1", match_fields=("customer_name",),
                priority=1,
            )
            enriched, = await client.enrich_ticket_details([ticket], [project])
            assert enriched.customer_name == "Khách hàng 1"
            assert enriched.subscriber_name == "Thuê bao 1"

    run_in_chromium(scenario)
