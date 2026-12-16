#!/usr/bin/env python3
"""A tiny GTK3 'AI chat app' used to validate AIHub's GUI2TUI driver.

Multiline input, a Send button, an Attach button (GTK file chooser), and
replies that stream in over ~2 seconds, like a real chat app.
Run:  python3 tests/fake_chat_gui.py   (needs python3-gi + gir1.2-gtk-3.0)
"""
import os

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402


class Chat(Gtk.Window):
    def __init__(self):
        super().__init__(title="FakeChat")
        self.set_default_size(600, 500)
        self.attached = []
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=8)
        self.add(box)
        self.log = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sc = Gtk.ScrolledWindow(vexpand=True)
        sc.add(self.log)
        box.pack_start(sc, True, True, 0)
        self.input = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD)
        self.input.get_accessible().set_name("Message")
        box.pack_start(self.input, False, False, 0)
        row = Gtk.Box(spacing=6)
        attach = Gtk.Button(label="Attach file")
        attach.connect("clicked", self.on_attach)
        send = Gtk.Button(label="Send")
        send.connect("clicked", self.on_send)
        row.pack_start(attach, False, False, 0)
        row.pack_end(send, False, False, 0)
        box.pack_start(row, False, False, 0)
        self.connect("destroy", Gtk.main_quit)

    def add_line(self, text):
        lab = Gtk.Label(label=text, xalign=0, wrap=True, selectable=False)
        self.log.pack_start(lab, False, False, 0)
        lab.show()
        return lab

    def on_attach(self, _):
        dlg = Gtk.FileChooserDialog(title="Choose a file", parent=self, action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Open", Gtk.ResponseType.OK)
        if dlg.run() == Gtk.ResponseType.OK and dlg.get_filename():
            self.attached.append(dlg.get_filename())
            self.add_line(f"[attached {os.path.basename(dlg.get_filename())}]")
        dlg.destroy()

    def on_send(self, _):
        buf = self.input.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        if not text.strip():
            return
        buf.set_text("")
        self.add_line("You: " + text)
        files = ", ".join(os.path.basename(f) for f in self.attached) or "none"
        self.attached = []
        reply = f"Assistant: I received {len(text.splitlines())} line(s); attachments: {files}. The answer is 42."
        lab = self.add_line("Assistant: …")
        words = reply.split(" ")
        state = {"i": 0}

        def tick():  # stream the reply word by word
            state["i"] += 2
            lab.set_text(" ".join(words[: state["i"]]))
            return state["i"] < len(words)

        GLib.timeout_add(150, tick)


if __name__ == "__main__":
    Chat().show_all()
    Gtk.main()
