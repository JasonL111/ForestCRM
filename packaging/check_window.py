"""Window checks shared by pytest and the isolated AppImage interpreter."""
from forest import i18n


def check_window(window):
    assert [action.text() for action in window.menuBar().actions()] == [
        i18n.tr(m) for m in ("库", "编辑", "显示", "联系人", "窗口", "帮助")]
    assert not hasattr(window.editor, "summary")
    assert window.editor.btn_contact.text() == i18n.tr("记一次互动…")
    assert window.editor.btn_exchange.text() == i18n.tr("记一次往来…")
    assert window.nav_capture.text_label.text() == i18n.tr("速记")
    assert window.capture_page.analyze.text() == i18n.tr("智能整理")
    assert not window.capture_page.save.isEnabled()
