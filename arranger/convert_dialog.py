"""Double-clickable offline Live helper entry point, packaged with zipapp."""
import sys

from arrangement_to_live import convert, main


def dialog():
    import tkinter as tk
    from tkinter import filedialog, messagebox

    root = tk.Tk()
    root.withdraw()
    try:
        project = filedialog.askopenfilename(title="1/4　保存した MixAble JSON", filetypes=[("Project", "*.json")])
        if not project:
            return
        folder = filedialog.askdirectory(title="2/4　元の音源をまとめたフォルダー")
        if not folder:
            return
        template = filedialog.askopenfilename(title="3/4　Live のテンプレート", filetypes=[("Ableton Live", "*.als")])
        if not template:
            return
        output = filedialog.asksaveasfilename(title="4/4　新しい名前で保存", initialfile="MixAble-edit.als",
                                            defaultextension=".als", filetypes=[("Ableton Live", "*.als")])
        if not output:
            return
        result = convert(project, folder, template, output)
        messagebox.showinfo("MixAble", f"{result['clips_written']} クリップを書き出しました。\n{output}\n"
                            + "\n".join(result["warnings"][:8]))
    except Exception as exc:
        messagebox.showerror("MixAble", str(exc))
    finally:
        root.destroy()


if __name__ == "__main__":
    main() if len(sys.argv) > 1 else dialog()
