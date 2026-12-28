"""
Painel do servidor (Tkinter): estado, pares conectados, log e configurações.

    python server_panel.py [-c server_config.json]
"""
import argparse
import json
import os
import subprocess
import sys
import tkinter as tk
from glob import glob
from tkinter import filedialog, messagebox, scrolledtext, ttk

from sharing import control, server_service
from sharing.headless import ConfigError, load_config
from sharing.refnodes import load_reference_nodes
from updates.installer import can_write

FROZEN = getattr(sys, "frozen", False)
APP = os.path.dirname(os.path.abspath(sys.executable if FROZEN else __file__))

# (seção, chave, rótulo, tipo, padrão)
FIELDS = [
    ("network", "listen_port", "Porta TCP", "int", 47778),
    ("network", "advertise", "Endereços públicos (um por linha)", "list", []),
    ("network", "allow_private_addresses", "Aceitar endereços de rede local", "bool", False),
    ("network", "ipv6_privacy_off", "Windows: IPv6 fixo", "bool", True),
    ("relay", "offer_relay", "Oferecer relay (gasta banda)", "bool", True),
    ("sharing", "serve_enabled", "Enviar pacotes a outros", "bool", True),
    ("updates", "auto", "Atualização automática", "bool", True),
]


def default_config():
    if os.name == "nt" and server_service.installed():
        return os.path.join(server_service.service_dir(), "server_config.json")
    base = APP if can_write(APP) else os.path.join(APP, "data")
    local = os.path.join(base, "server_config.json")
    if os.name != "nt" and not os.path.exists(local) and os.path.exists("/opt/ucd/server_config.json"):
        return "/opt/ucd/server_config.json"          # instalação systemd de deploy/ucd-node.service
    return local


def read_json(path, default):
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except FileNotFoundError:
        return default
    if not isinstance(data, dict):
        raise ValueError(f"{path}: esperado um objeto {{ }}")
    return data


def save_json(path, data, check):
    """Grava num temporário, confere com `check(temporário)` e só então substitui o original."""
    tmp = path + ".painel.json"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        check(tmp)
        if os.name != "nt" and os.path.exists(path):   # mantém dono e permissões (painel com sudo)
            st = os.stat(path)
            os.chmod(tmp, st.st_mode & 0o777)
            try:
                os.chown(tmp, st.st_uid, st.st_gid)
            except PermissionError:
                pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def check_refs(path):
    errors = load_reference_nodes(path).errors
    if errors:
        raise ConfigError("\n".join(errors))


def lines(widget):
    return [t.strip() for t in widget.get("1.0", "end").splitlines() if t.strip()]


class Panel:
    def __init__(self, root, config):
        self.root, self.config = root, os.path.abspath(config)
        root.title("UCD - Painel do servidor")
        icon = os.path.join(getattr(sys, "_MEIPASS", APP), "assets", "icons", "server.png")
        if os.path.isfile(icon):
            root.iconphoto(True, tk.PhotoImage(file=icon))
        root.geometry("640x560")
        self.path_label = ttk.Label(root, wraplength=620)
        self.path_label.pack(fill="x", padx=8, pady=4)
        bar = ttk.Frame(root)
        bar.pack(fill="x", padx=8)
        for text, action in (("Iniciar", self.start), ("Reiniciar", lambda: self.command("restart")),
                             ("Parar", self.stop), ("Abrir configuração...", self.choose)):
            ttk.Button(bar, text=text, command=action).pack(side="left", padx=2)
        if os.name == "nt":
            ttk.Button(bar, text="Como administrador", command=self.elevate).pack(side="right")
        tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True, padx=8, pady=8)
        self.status = self.text_tab(tabs, "Estado")
        self.log = self.text_tab(tabs, "Log")
        self.build_settings(tabs)
        self.load()
        self.refresh()

    def text_tab(self, tabs, title):
        box = scrolledtext.ScrolledText(tabs, wrap="word", state="disabled")
        tabs.add(box, text=title)
        return box

    def build_settings(self, tabs):
        page = ttk.Frame(tabs, padding=8)
        tabs.add(page, text="Configurações")
        page.columnconfigure(1, weight=1)
        self.widgets = []
        rows = [(label, kind) for _, _, label, kind, _ in FIELDS]
        rows += [("Bootstrap (IP:porta ou [IPv6]:porta)", "list"), ("Sementes (ucd://...)", "list")]
        for row, (label, kind) in enumerate(rows):
            ttk.Label(page, text=label).grid(row=row, column=0, sticky="nw", pady=2)
            if kind == "bool":
                var = tk.BooleanVar()
                ttk.Checkbutton(page, variable=var).grid(row=row, column=1, sticky="w")
            elif kind == "int":
                var = tk.StringVar()
                ttk.Entry(page, textvariable=var, width=8).grid(row=row, column=1, sticky="w")
            else:
                var = tk.Text(page, height=3, width=30)
                var.grid(row=row, column=1, sticky="ew", pady=2)
            self.widgets.append(var)
        ttk.Button(page, text="Salvar e reiniciar", command=self.save).grid(row=len(rows), column=1, sticky="e", pady=8)

    # ------------------------------------------------------------ arquivos
    def refs_path(self, raw):
        folder = os.path.dirname(self.config)
        explicit = (raw.get("network") or {}).get("reference_file")
        if explicit:
            return os.path.join(folder, explicit)
        local = os.path.join(folder, "reference_nodes.json")
        beside = os.path.join(APP, "reference_nodes.json")
        return beside if not os.path.exists(local) and os.path.exists(beside) else local

    def data_dir(self):
        try:
            raw = read_json(self.config, {})
        except (OSError, ValueError):
            raw = {}
        return os.path.join(os.path.dirname(self.config), raw.get("data_dir") or "data/server")

    def load(self):
        self.path_label["text"] = "Configuração: " + self.config
        try:
            raw = read_json(self.config, {})
            refs = read_json(self.refs_path(raw), {})
        except (OSError, ValueError) as exc:
            messagebox.showerror("Não consegui ler", str(exc))
            return
        values = [(raw.get(s) or {}).get(k, d) for s, k, _, _, d in FIELDS]
        values += [refs.get("bootstrap", []), refs.get("seeds", [])]
        for widget, value in zip(self.widgets, values):
            if isinstance(widget, tk.Text):
                widget.delete("1.0", "end")
                widget.insert("1.0", "\n".join(v if isinstance(v, str) else json.dumps(v) for v in value or []))
            else:
                widget.set("" if value is None else value)
        self.loaded = [self.value(w) for w in self.widgets]

    @staticmethod
    def value(widget):
        return lines(widget) if isinstance(widget, tk.Text) else widget.get()

    def save(self):
        try:
            raw = read_json(self.config, {})
            refs_file = self.refs_path(raw)
            values = [self.value(w) for w in self.widgets]
            changed = False
            for (section, key, _, kind, _), value, old in zip(FIELDS, values, self.loaded):
                if value == old:
                    continue                      # só grava o que mudou
                if kind == "int":
                    value = int(value) if str(value).strip() else None
                raw.setdefault(section, {})[key] = value
                changed = True
            if changed:
                save_json(self.config, raw, load_config)
            if values[-2:] != self.loaded[-2:]:
                refs = read_json(refs_file, {"v": 1})
                for key, value, old in zip(("bootstrap", "seeds"), values[-2:], self.loaded[-2:]):
                    if value != old:
                        refs[key] = [json.loads(v) if v.startswith("{") else v for v in value]
                save_json(refs_file, refs, check_refs)
        except PermissionError:
            messagebox.showerror("Sem permissão", "Abra o painel como administrador (Linux: sudo).")
            return
        except (OSError, ValueError, ConfigError) as exc:
            messagebox.showerror("Não foi salvo", str(exc))
            return
        self.loaded = values
        self.command("restart", quiet=True)
        messagebox.showinfo("Painel", "Configurações salvas.")

    def choose(self):
        path = filedialog.askopenfilename(filetypes=[("Configuração", "*.json")])
        if path:
            self.config = path
            self.load()

    # ------------------------------------------------------------ servidor
    def command(self, cmd, quiet=False):
        try:
            reply = control.call(self.data_dir(), cmd)
        except control.ControlError as exc:
            reply = {"error": str(exc)}
        if reply.get("error") and not quiet:
            messagebox.showwarning("Painel", reply["error"])

    def stop(self):
        note = ""
        if os.name == "nt" and server_service.installed():
            note = "\n\nA tarefa do Windows religa o servidor em até 5 minutos."
        if messagebox.askyesno("Parar", "Parar o servidor?" + note):
            self.command("stop")

    def start(self):
        try:
            control.call(self.data_dir(), "status")
            return                                           # já está rodando
        except control.ControlError:
            pass
        options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            options["creationflags"] = 0x08000000            # sem janela
        else:
            options["start_new_session"] = True              # continua se o painel fechar
        if os.name == "nt" and server_service.installed():
            args = ["schtasks", "/Run", "/TN", server_service.TASK_NAME]
        else:
            if FROZEN:
                found = sorted(glob(os.path.join(APP, "UCD-Servidor*.exe" if os.name == "nt" else "UCD-Servidor*")))
                exe = found[0] if found else os.path.join(APP, "UCD-Servidor")
                args = [exe]
                options["env"] = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
            else:
                args = [sys.executable, os.path.join(APP, "main_terminal.py")]
            args += ["-c", self.config]
            if not os.path.exists(self.config):
                messagebox.showwarning("Iniciar", "Configuração não encontrada. Use \"Abrir configuração...\".")
                return
        try:
            if args[0] == "schtasks":
                if subprocess.run(args, **options).returncode != 0:
                    messagebox.showwarning("Iniciar", "A tarefa não iniciou: abra o painel como administrador.")
            else:
                subprocess.Popen(args, **options)
        except OSError as exc:
            messagebox.showerror("Iniciar", str(exc))

    def elevate(self):
        args = ([sys.executable] if FROZEN else [sys.executable, os.path.abspath(__file__)]) + ["-c", self.config]
        import ctypes
        code = ctypes.windll.shell32.ShellExecuteW(None, "runas", args[0], subprocess.list2cmdline(args[1:]), None, 1)
        if code > 32:
            self.root.destroy()

    def show(self, box, text):
        if box.get("1.0", "end-1c") == text:
            return
        position = box.yview()
        box["state"] = "normal"
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box["state"] = "disabled"
        if box is self.log and position[1] > 0.98:
            box.see("end")
        else:
            box.yview_moveto(position[0])

    def refresh(self):
        data = self.data_dir()
        try:
            s = control.call(data, "status", timeout=1.0)
            out = ["Servidor: " + ("RODANDO" if s.get("ready") else "iniciando..."),
                   f"Processo: {s.get('pid')}", f"Porta TCP: {s.get('port')}", f"Id do nó: {s.get('node_id')}",
                   f"Vizinhos conectados: {s.get('neighbors', 0)}", "", s.get("summary", "")]
            if not s.get("authorized"):
                out.append("Modo leitura: abra como administrador para ver pares, log e controlar.")
            out += ["", "Pares:"] + [f"  {p.get('address')}  {p.get('short_id')}  ({'saída' if p.get('outbound') else 'entrada'})"
                                for p in s.get("peers", [])]
            out += ["", "Convites:"] + ["  " + i for i in s.get("invites", [])]
            log = control.call(data, "log", timeout=1.0)
            self.show(self.log, log.get("text") or log.get("error", ""))
        except control.ControlError as exc:
            out = ["Servidor: PARADO ou inacessível", str(exc), "Pasta de dados: " + data]
        self.show(self.status, "\n".join(out))
        self.root.after(2000, self.refresh)


def main():
    parser = argparse.ArgumentParser(description="Painel do servidor UCD")
    parser.add_argument("-c", "--config")
    args = parser.parse_args()
    root = tk.Tk()
    Panel(root, args.config or default_config())
    root.mainloop()


if __name__ == "__main__":
    main()
