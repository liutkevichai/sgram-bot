import pytest

from bot import texts
from bot.services.catalog import PdfItem, item_key
from bot.tg.keyboards import (
    MenuCallback,
    PdfCallback,
    Section,
    back_kb,
    main_menu_kb,
    pdf_list_kb,
    review_gift_kb,
    review_gift_send_kb,
    to_main_menu_kb,
)

MANAGER = "https://t.me/manager"
CHANNEL = "https://t.me/channel"


def all_buttons(markup):
    return [button for row in markup.inline_keyboard for button in row]


def test_main_menu_layout():
    buttons = all_buttons(main_menu_kb(MANAGER, CHANNEL))
    assert [b.text for b in buttons] == [
        texts.BTN_SUPPORT,
        texts.BTN_GUIDES,
        texts.BTN_INSTRUCTIONS,
        texts.BTN_REVIEW_GIFT,
        texts.BTN_CHANNEL,
    ]
    assert buttons[0].url == MANAGER
    assert buttons[4].url == CHANNEL
    sections = [MenuCallback.unpack(b.callback_data).section for b in buttons[1:4]]
    assert sections == [Section.GUIDES, Section.INSTRUCTIONS, Section.REVIEW_GIFT]


def test_review_gift_has_continue_and_back():
    go_on, back = all_buttons(review_gift_kb())
    assert go_on.text == texts.BTN_CONTINUE
    assert MenuCallback.unpack(go_on.callback_data).section == Section.REVIEW_GIFT_SEND
    assert MenuCallback.unpack(back.callback_data).section == Section.MAIN


def test_review_gift_send_has_manager_and_back_to_instruction():
    manager, back = all_buttons(review_gift_send_kb(MANAGER))
    assert manager.text == texts.BTN_WRITE_MANAGER
    assert manager.url == MANAGER
    assert back.text == texts.BTN_BACK
    assert MenuCallback.unpack(back.callback_data).section == Section.REVIEW_GIFT


def test_back_leads_to_main_menu():
    (back,) = all_buttons(back_kb())
    assert back.text == texts.BTN_BACK
    assert MenuCallback.unpack(back.callback_data).section == Section.MAIN


@pytest.mark.parametrize("section", list(Section))
def test_callback_data_fits_telegram_limit(section):
    packed = MenuCallback(section=section).pack()
    assert len(packed.encode("utf-8")) <= 64
    assert MenuCallback.unpack(packed).section == section


def test_pdf_list_has_item_buttons_and_back():
    items = [PdfItem(key=item_key(f), button=f, file=f, message="m") for f in ("a.pdf", "b.pdf")]
    *pdf_buttons, back = all_buttons(pdf_list_kb(items))
    assert [b.text for b in pdf_buttons] == ["a.pdf", "b.pdf"]
    assert [PdfCallback.unpack(b.callback_data).key for b in pdf_buttons] == [
        item_key("a.pdf"),
        item_key("b.pdf"),
    ]
    assert MenuCallback.unpack(back.callback_data).section == Section.MAIN


def test_to_main_menu_button():
    (button,) = all_buttons(to_main_menu_kb())
    assert button.text == texts.BTN_TO_MAIN
    assert MenuCallback.unpack(button.callback_data).section == Section.MAIN


def test_pdf_callback_fits_telegram_limit():
    packed = PdfCallback(key=item_key("instr/Очень длинное имя файла инструкции.pdf")).pack()
    assert len(packed.encode("utf-8")) <= 64
