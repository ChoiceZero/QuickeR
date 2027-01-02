"""Saved QR codes stay readable, are never replaced by accident and survive a bad settings file."""
import datetime
import json
import os
import zipfile

import flet as ft
import PIL.Image
import pytest
import qrcode

from conftest import app, walk
from test_app_flows import (
    decode,
    is_button,
    is_field,
    library_tile,
    library_titles,
    open_creator,
    save_qr_png,
)


def pick(monkeypatch, *paths, folder=None):
    """Makes the system file dialogs return these files or this folder."""

    class FakePicker:
        async def pick_files(self, **kwargs):
            return [ft.FilePickerFile(id=i, name=os.path.basename(p), size=1, path=str(p)) for i, p in enumerate(paths)]

        async def get_directory_path(self, **kwargs):
            return str(folder)

    monkeypatch.setattr(app.ft, "FilePicker", FakePicker)


def is_text_button(label):
    return lambda c: isinstance(c, ft.TextButton) and c.content == label


def is_icon_button(icon):
    return lambda c: isinstance(c, ft.IconButton) and c.icon == icon


def open_dialog(driver):
    return driver.find(lambda c: isinstance(c, ft.AlertDialog) and c.open)


def form_columns(driver):
    """The per-type forms: the columns that sit next to the "Text/URL" one."""
    url_field = driver.find(is_field("Enter URL or text"))
    main = driver.find(lambda c: isinstance(c, ft.ExpansionTile) and isinstance(c.controls, ft.Column) and url_field in walk(c))
    return [c for c in main.controls.controls if isinstance(c, ft.Column)]


async def choose_type(driver, qr_type):
    dropdown = driver.find(lambda c: isinstance(c, ft.Dropdown) and c.value == "Text/URL")
    driver.session.apply_patch(dropdown._i, {"value": qr_type})
    await driver.event(dropdown, "select", qr_type)


async def save_as(driver, name):
    await driver.type_text(driver.find(is_field("Name your QR code")), name)
    await driver.click(driver.find(is_button("Save QR")))


async def test_every_saved_qr_is_listed(start_app, data_dir):
    # OpenCV's classic detector can't read these clean codes, so they used to vanish.
    for i in (0, 4, 8):
        save_qr_png(data_dir / "qr_codes", f"Note {i}", f"Note {i}: " + "Lorem ipsum dolor sit amet, consectetur. " * (12 + i % 8))
    save_qr_png(data_dir / "qr_codes", "Café ñandú", "https://example.com/cafe")
    PIL.Image.new("RGB", (50, 50), "white").save(data_dir / "qr_codes" / "Broken.png")

    driver = await start_app()

    assert set(library_titles(driver)) == {"Note 0", "Note 4", "Note 8", "Café ñandú", "Broken"}
    unreadable = [t for t in driver.find_all(lambda c: isinstance(c, ft.ListTile)) if "could not be read" in driver.text_of(t)]
    assert [t.title.value for t in unreadable] == ["Broken"]


async def test_details_show_the_real_colors(start_app, data_dir):
    qr = qrcode.QRCode()
    qr.add_data("colors")
    qr.make_image(fill_color="#1e88e5", back_color="#ffffd5").save(data_dir / "qr_codes" / "Blue.png")
    driver = await start_app()

    await driver.click(library_tile(driver, "Blue"))

    shown = " ".join(driver.text_of(root) for root in driver.roots())
    assert "#1e88e5" in shown and "#ffffd5" in shown


async def test_deleting_a_qr_clears_its_details(start_app, data_dir):
    save_qr_png(data_dir / "qr_codes", "Old", "https://example.com/old")
    driver = await start_app()
    await driver.click(library_tile(driver, "Old"))

    await driver.click(driver.find(is_icon_button(ft.Icons.DELETE_ROUNDED)))
    await driver.click(next(b for b in open_dialog(driver).actions if b.content == "Delete"))

    assert library_titles(driver) == []
    assert os.listdir(data_dir / "qr_codes") == []
    assert "https://example.com/old" not in " ".join(driver.text_of(c) for c in driver.page.controls)


async def test_pinning_keeps_the_creation_day(start_app, data_dir):
    path = save_qr_png(data_dir / "qr_codes", "Ticket", "https://example.com/ticket")
    os.utime(path, (1_700_000_000, 1_700_000_000))
    day = app.time.strftime("%Y-%m-%d", app.time.localtime(app.get_creation_time(path)))
    driver = await start_app()
    await driver.click(library_tile(driver, "Ticket"))

    await driver.click(driver.find(is_icon_button(ft.Icons.PUSH_PIN_OUTLINED)))

    view = driver.find(lambda c: isinstance(c, ft.ResponsiveRow) and c.controls)
    assert [c.value for c in view.controls if isinstance(c, ft.Text)] == [day]


async def test_importing_an_image_never_shares_a_name(start_app, data_dir, tmp_path, monkeypatch):
    save_qr_png(data_dir / "qr_codes", "menu", "https://example.com/mine")
    source = tmp_path / "menu.JPG"
    qrcode.make("https://example.com/theirs").convert("RGB").save(source)
    pick(monkeypatch, source)
    driver = await start_app()

    await driver.click(driver.find(lambda c: isinstance(c, ft.FloatingActionButton) and getattr(c.icon, "icon", None) == ft.Icons.ADD_PHOTO_ALTERNATE_ROUNDED))

    assert sorted(library_titles(driver)) == ["menu", "menu_1"]
    assert decode(app.get_qr_image_path("menu")) == "https://example.com/mine"
    assert decode(app.get_qr_image_path("menu_1")) == "https://example.com/theirs"


async def test_importing_an_image_without_a_qr_says_so(start_app, data_dir, tmp_path, monkeypatch):
    PIL.Image.new("RGB", (50, 50), "white").save(tmp_path / "cat.png")
    pick(monkeypatch, tmp_path / "cat.png")
    driver = await start_app()

    await driver.click(driver.find(lambda c: isinstance(c, ft.FloatingActionButton) and getattr(c.icon, "icon", None) == ft.Icons.ADD_PHOTO_ALTERNATE_ROUNDED))

    assert "No QR code was found" in driver.text_of(open_dialog(driver).content)
    assert os.listdir(data_dir / "qr_codes") == []


async def test_svg_files_are_not_offered_or_imported(start_app, data_dir, tmp_path, monkeypatch):
    svg = tmp_path / "code.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    seen_extensions = []

    class RecordingPicker:
        async def pick_files(self, **kwargs):
            seen_extensions.append(kwargs.get("allowed_extensions"))
            return [ft.FilePickerFile(id=0, name=svg.name, size=1, path=str(svg))]

    monkeypatch.setattr(app.ft, "FilePicker", RecordingPicker)
    driver = await start_app()

    await driver.click(driver.find(lambda c: isinstance(c, ft.FloatingActionButton) and getattr(c.icon, "icon", None) == ft.Icons.ADD_PHOTO_ALTERNATE_ROUNDED))

    assert "svg" not in seen_extensions[0]
    assert "Unsupported file type" in driver.text_of(open_dialog(driver).content)
    assert os.listdir(data_dir / "qr_codes") == []

    archive = tmp_path / "with_svg.zip"
    with zipfile.ZipFile(archive, "w") as zipf:
        zipf.writestr("qr_codes/vector.svg", svg.read_text())
    pick(monkeypatch, archive)
    await driver.click(driver.find(is_button("Import Library")))

    assert "vector.svg" in driver.text_of(driver.page._dialogs.controls[-1].content)
    assert os.listdir(data_dir / "qr_codes") == []


async def test_library_zip_round_trip(start_app, data_dir, tmp_path, monkeypatch):
    save_qr_png(data_dir / "qr_codes", "Shop", "https://example.com/shop")
    save_qr_png(data_dir / "pinned_qr_codes", "Home", "https://example.com/home")
    backup = tmp_path / "QuickeR_Library.zip"
    backup.write_bytes(b"an older backup")
    driver = await start_app()

    pick(monkeypatch, folder=tmp_path)
    await driver.click(driver.find(is_button("Export Library")))
    new_backup = tmp_path / "QuickeR_Library_1.zip"
    assert backup.read_bytes() == b"an older backup"

    with zipfile.ZipFile(new_backup, "a") as zipf:
        zipf.write(data_dir / "qr_codes" / "Shop.png", "qr_codes/LOUD.PNG")
        zipf.writestr("__MACOSX/._Shop.png", b"junk")
    pick(monkeypatch, new_backup)
    await driver.click(driver.find(is_button("Import Library")))

    assert sorted(library_titles(driver)) == ["Home", "Home_1", "LOUD", "Shop", "Shop_1"]
    assert sorted(os.listdir(data_dir / "pinned_qr_codes")) == ["Home.png", "Home_1.png"]
    assert app.get_qr_image_path("LOUD")


async def test_gallery_export_keeps_the_name_and_existing_files(start_app, data_dir, tmp_path, monkeypatch):
    save_qr_png(data_dir / "qr_codes", "Beach", "https://example.com/beach")
    (tmp_path / "Beach.png").write_bytes(b"a holiday photo")
    monkeypatch.setattr(app, "get_pictures_folder", lambda: str(tmp_path))
    driver = await start_app()
    await driver.click(library_tile(driver, "Beach"))
    await driver.click(driver.find(is_button("Export options")))
    export_dialog = open_dialog(driver)

    # The client reports the closed dialog while the export is still starting.
    gallery = driver.find(is_button("Gallery"))
    await driver.session.dispatch_event(gallery._i, "click", None)
    await app.asyncio.sleep(0.02)
    await driver.event(export_dialog, "dismiss")

    assert (tmp_path / "Beach.png").read_bytes() == b"a holiday photo"
    assert decode(str(tmp_path / "Beach_1.png")) == "https://example.com/beach"


async def test_stl_export_from_the_dialog(start_app, data_dir, tmp_path, monkeypatch):
    save_qr_png(data_dir / "qr_codes", "Coaster", "https://example.com/hello-world")
    pick(monkeypatch, folder=tmp_path)
    driver = await start_app()
    await driver.click(library_tile(driver, "Coaster"))
    await driver.click(driver.find(is_button("Export options")))
    await driver.click(driver.find(is_button(".STL")))
    await driver.click(driver.find(is_text_button("No, keep as is")))
    await driver.settle(1)

    assert "STL Complete!" in driver.text_of(open_dialog(driver).title)
    # One box per module; one per pixel made this file 90 MB.
    assert 10_000 < (tmp_path / "Coaster.stl").stat().st_size < 3_000_000


async def test_android_gallery_export_asks_for_a_folder(start_app, data_dir, tmp_path, monkeypatch):
    save_qr_png(data_dir / "qr_codes", "Beach", "https://example.com/beach")
    pick(monkeypatch, folder=tmp_path)
    monkeypatch.setattr(app.platform, "system", lambda: "Android")
    driver = await start_app()
    await driver.click(library_tile(driver, "Beach"))
    await driver.click(driver.find(is_button("Export options")))
    export_dialog = open_dialog(driver)
    await driver.click(driver.find(is_button("Gallery")))
    if not export_dialog.open:
        await driver.event(export_dialog, "dismiss")

    await driver.click(driver.find(is_text_button("Continue")))

    assert decode(str(tmp_path / "Beach.png")) == "https://example.com/beach"


@pytest.mark.parametrize("broken", ["", "{\"Theme_color\": \"#ff", "[]", "{}"])
async def test_a_broken_settings_file_does_not_stop_the_app(start_app, data_dir, broken):
    (data_dir / "settings.json").write_text(broken)

    driver = await start_app()

    # Back to a first launch: walk the tutorial to the end, once back and forth.
    for label in ("Get Started", "Next"):
        await driver.click(driver.find(lambda c: isinstance(c, ft.Button) and driver.text_of(c) == label))
    await driver.click(driver.find(lambda c: isinstance(c, ft.Button) and driver.text_of(c) == "Tutorial"))
    screens = driver.find(lambda c: isinstance(c, ft.Stack)).controls

    def shown():
        return [i for i, screen in enumerate(screens) if screen.offset == ft.Offset(0, 0)]

    async def press(label):
        await driver.click(next(c for c in screens[shown()[0]].controls if isinstance(c, ft.Button) and (c.content == label or driver.text_of(c) == label)))

    seen = shown()
    for label in ("Next", "Back", "Next", "Next", "Next", "Finish"):
        await press(label)
        seen += shown()
    assert seen == [3, 4, 3, 4, 5, 6, 7]
    await press("Proceed to app")

    assert json.loads((data_dir / "settings.json").read_text())["First_run"] is False
    assert driver.find_all(is_button("Export Library"))


@pytest.mark.parametrize("qr_type, fields, content", [
    ("WIFI", {"Enter network name": "My;Net", "Enter network password": r'a;b\c:"d,'}, r'WIFI:S:My\;Net;T:WPA2;P:a\;b\\c\:\"d\,;;'),
    ("SMS", {"123": "34", "Enter phone number": "600111222", "Enter message": "Hi: there"}, "SMSTO:+34600111222:Hi: there"),
    ("Location", {"Latitude": "43,035", "Longitude": "-2,77"}, "geo:43.035,-2.77"),
])
async def test_codes_follow_their_format(start_app, data_dir, qr_type, fields, content):
    driver = await start_app()
    await open_creator(driver)
    await choose_type(driver, qr_type)
    for hint, value in fields.items():
        # The phone and contact forms use the same hints, so look only in the form on screen.
        forms = [c for c in form_columns(driver) if c.visible]
        await driver.type_text(next(f for form in forms for f in walk(form) if is_field(hint)(f)), value)
    await save_as(driver, "Code")

    assert decode(str(data_dir / "qr_codes" / "Code.png")) == content
    if qr_type == "WIFI":
        wifi = app.parse_qr_content(content)[1]
        assert (wifi["ssid"], wifi["password"]) == tuple(fields.values())


async def type_in_form(driver, fields):
    for hint, value in fields.items():
        forms = [c for c in form_columns(driver) if c.visible]
        await driver.type_text(next(f for form in forms for f in walk(form) if is_field(hint)(f)), value)


@pytest.mark.parametrize("latitude, longitude", [("43.035, -2.779", "1"), ("north", "1"), ("91", "1"), ("1", "181")])
async def test_bad_coordinates_are_not_saved(start_app, data_dir, latitude, longitude):
    driver = await start_app()
    await open_creator(driver)
    await choose_type(driver, "Location")
    await type_in_form(driver, {"Latitude": latitude, "Longitude": longitude})
    await save_as(driver, "Place")

    assert "decimal format" in driver.text_of(open_dialog(driver).content)
    assert os.listdir(data_dir / "qr_codes") == []


async def test_event_needs_its_own_times_in_order(start_app, data_dir):
    driver = await start_app()
    dates = driver.find(lambda c: isinstance(c, ft.DateRangePicker))
    start, end = [c for c in driver.page.overlay if isinstance(c, ft.TimePicker)]

    async def fill_in(name):
        await open_creator(driver)
        await type_in_form(driver, {"Event title": name, "Location name": "Home"})
        dates.start_value = dates.end_value = datetime.datetime(2027, 1, 5).astimezone()

    await choose_type(driver, "Event")
    await fill_in("Party")
    await save_as(driver, "Party")  # no times picked yet
    assert driver.text_of(open_dialog(driver).title) == "Missing required fields"

    start.value, end.value = datetime.time(18), datetime.time(9)
    await save_as(driver, "Party")
    assert "end before it starts" in driver.text_of(driver.page._dialogs.controls[-1].content)
    assert os.listdir(data_dir / "qr_codes") == []

    end.value = datetime.time(21)
    await save_as(driver, "Party")
    saved = decode(str(data_dir / "qr_codes" / "Party.png"))
    assert "DTSTART:20270105T180000\r\nDTEND:20270105T210000\r\n" in saved

    await fill_in("Second")  # the first event's times must not carry over
    await save_as(driver, "Second")
    assert os.listdir(data_dir / "qr_codes") == ["Party.png"]


async def test_creator_opens_without_the_last_code(start_app, data_dir):
    driver = await start_app()

    def preview():
        return driver.find(lambda c: isinstance(c, ft.Image) and str(c.src).startswith("data:image/png")).src

    await open_creator(driver)
    await driver.type_text(driver.find(is_field("Enter URL or text")), "https://example.com/first")
    first = preview()
    await save_as(driver, "First")

    assert preview() != first


@pytest.mark.parametrize("name", [".", "..", ".hidden"])
async def test_names_that_hide_the_file_are_rejected(start_app, data_dir, name):
    driver = await start_app()
    await open_creator(driver)
    await driver.type_text(driver.find(is_field("Enter URL or text")), "hello")
    await save_as(driver, name)

    assert "invalid characters" in driver.text_of(open_dialog(driver).content)
    assert os.listdir(data_dir / "qr_codes") == []


async def test_export_rejects_names_that_are_paths(start_app, data_dir, tmp_path, monkeypatch):
    save_qr_png(data_dir / "qr_codes", "Menu", "https://example.com/menu")
    pictures = tmp_path / "pictures"
    pictures.mkdir()
    monkeypatch.setattr(app, "get_pictures_folder", lambda: str(pictures))
    driver = await start_app()
    await driver.click(library_tile(driver, "Menu"))
    await driver.click(driver.find(is_button("Export options")))
    await driver.type_text(driver.find(is_field("Filename")), "../Menu")
    await driver.click(driver.find(is_button("Gallery")))

    assert "invalid characters" in driver.text_of(driver.page._dialogs.controls[-1].content)
    assert not (tmp_path / "Menu.png").exists()


async def test_system_appearance_follows_the_system(start_app, data_dir):
    driver = await start_app()
    driver.session.apply_page_patch({"platform_brightness": "dark"})

    await driver.click(driver.find(is_button("Dark")))
    await driver.click(driver.find(is_button("System")))

    assert driver.page.theme_mode == ft.ThemeMode.SYSTEM


async def test_save_uses_what_was_just_typed(start_app, data_dir):
    driver = await start_app()
    await open_creator(driver)
    await driver.type_text(driver.find(is_field("Name your QR code")), "Fast")
    content = driver.find(is_field("Enter URL or text"))
    await driver.type_text(content, "https://example.com/first")

    driver.session.apply_patch(content._i, {"value": "https://example.com/second"})
    await driver.session.dispatch_event(content._i, "change", content.value)
    await driver.click(driver.find(is_button("Save QR")))

    assert decode(str(data_dir / "qr_codes" / "Fast.png")) == "https://example.com/second"


async def test_content_that_does_not_fit_is_not_saved(start_app, data_dir):
    driver = await start_app()
    await open_creator(driver)
    await driver.type_text(driver.find(is_field("Enter URL or text")), "a" * 5000)
    await save_as(driver, "Huge")

    assert "too long" in driver.text_of(open_dialog(driver).content)
    assert os.listdir(data_dir / "qr_codes") == []


async def test_order_and_layout_buttons_survive_a_language_change(start_app, data_dir):
    save_qr_png(data_dir / "qr_codes", "Shop", "https://example.com/shop")
    driver = await start_app()
    await driver.click(driver.find(is_icon_button(ft.Icons.ARROW_DOWNWARD_ROUNDED)))
    await driver.click(driver.find(is_button("Grid")))

    languages = driver.find(lambda c: isinstance(c, ft.Dropdown) and c.value == "en")
    driver.session.apply_patch(languages._i, {"value": "es"})
    await driver.event(languages, "select", "es")

    assert driver.find_all(is_icon_button(ft.Icons.ARROW_UPWARD_ROUNDED))
    assert driver.find(is_button("Cuadrícula")).bgcolor == ft.Colors.SECONDARY_CONTAINER
