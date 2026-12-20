"""Exercise bundled GTK's Wayland startup without a GPU or a desktop session."""
import os
import socket
from struct import pack, unpack, unpack_from
import subprocess
import tempfile


PROBE = """
from pathlib import Path
from forest import bundle
bundle.prepare_gtk()
import gi
gi.require_versions({"Gtk": "4.0", "Adw": "1"})
from gi.repository import Adw, Gdk, Gtk
assert Adw.get_major_version() == 1
display = Gdk.Display.get_default()
assert display is not None and display.__gtype__.name == "GdkWaylandDisplay"
maps = Path("/proc/self/maps").read_text()
for lib in ("libgtk-4.so.1", "libadwaita-1.so.0"):
    assert str(bundle.ROOT / "gtk/lib" / lib) in maps, lib
"""


def uint(value):
    return pack("I", value)


def array(data):
    return uint(len(data)) + data + bytes(-len(data) % 4)


def serve(sock, advertised):
    """Answer the registry, sync and default feedback requests made by Gtk.init_check."""
    def emit(obj, opcode, data=b"", fd=None):
        rights = [] if fd is None else [(socket.SOL_SOCKET, socket.SCM_RIGHTS, uint(fd))]
        header = pack("IHH", obj, opcode, 8 + len(data))
        sent = sock.sendmsg([header, data], rights)
        assert sent == len(header) + len(data)

    globals_ = [("wl_compositor", 5), ("wl_shm", 1), ("wl_data_device_manager", 3),
                ("xdg_wm_base", 5), ("zwp_linux_dmabuf_v1", advertised)]
    registry = dmabuf = negotiated = None
    with sock.makefile("rb") as stream:
        while True:
            try:
                header = stream.read(8)
            except ConnectionResetError:
                # GTK may exit with unread compositor events after initialization.
                break
            if not header:
                break
            obj, opcode, size = unpack("IHH", header)
            data = stream.read(size - 8)
            if obj == 1 and opcode == 1:  # wl_display.get_registry
                registry, = unpack("I", data)
                for index, (name, version) in enumerate(globals_, 1):
                    emit(registry, 0, uint(index) + array(name.encode() + b"\0") + uint(version))
            elif obj == 1 and opcode == 0:  # wl_display.sync
                callback, = unpack("I", data)
                emit(callback, 0, uint(1))
                emit(1, 1, uint(callback))  # delete_id
            elif obj == registry:  # wl_registry.bind
                index, = unpack_from("I", data)
                version, target = unpack_from("II", data, len(data) - 8)
                name = globals_[index - 1][0]
                if name == "zwp_linux_dmabuf_v1":
                    dmabuf, bound = target, version
                elif name == "wl_shm":
                    emit(target, 0, uint(0))
                    emit(target, 0, uint(1))
            elif obj == dmabuf and opcode == 2:  # get_default_feedback
                feedback, = unpack("I", data)
                with tempfile.TemporaryFile() as table:
                    table.write(pack("4sIQ", b"XR24", 0, 0))
                    table.flush()
                    emit(feedback, 1, uint(16), table.fileno())  # format_table
                device = array(pack("Q", os.makedev(226, 128)))
                # v6 replaces main_device with the sampling tranche flag.
                if bound < 6:
                    emit(feedback, 2, device)
                emit(feedback, 4, device)  # tranche_target_device
                emit(feedback, 5, array(pack("H", 0)))  # tranche_formats
                emit(feedback, 6, uint(2 if bound >= 6 else 0))  # tranche_flags
                emit(feedback, 3)  # tranche_done
                emit(feedback, 0)  # done
                negotiated = bound
    return negotiated


for advertised in (6, 5, 4):
    server, client = socket.socketpair()
    with server, client, tempfile.TemporaryDirectory() as home:
        server.settimeout(15)
        env = dict(HOME=home, XDG_RUNTIME_DIR=home, WAYLAND_SOCKET=str(client.fileno()),
                   GDK_BACKEND="wayland", GSK_RENDERER="cairo", GSETTINGS_BACKEND="memory")
        with subprocess.Popen(["python/bin/forest-gtk", "-IB", "-c", PROBE],
                              env=env, pass_fds=(client.fileno(),)) as proc:
            client.close()
            try:
                negotiated = serve(server, advertised)
                status = proc.wait(timeout=10)
            finally:
                if proc.poll() is None:
                    proc.kill()
        print(f"DMA-BUF advertised={advertised} negotiated={negotiated} GTK status={status}")
        assert status == 0 and negotiated == min(advertised, 5)
