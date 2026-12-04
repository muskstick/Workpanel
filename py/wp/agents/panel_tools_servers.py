"""面板工具：服务器的名称和地址（和 C# 版 PanelTools.Servers.cs 一样）。密码、密钥、身份指纹只能由用户自己填。"""
import importlib

from wp.agents import panel_tools as pt
from wp.agents import tools_files
from wp.core import model

fail = tools_files.fail


def _drop_link(k, server):
    """断开旧连接（服务器那一块提供；还没有就算了）。记住的身份指纹不动，对不上时由用户决定。"""
    try:
        link = importlib.import_module("wp.servers.link")
    except ModuleNotFoundError as e:
        if e.name in ("wp.servers.link", "wp.servers"):
            return
        raise
    fn = getattr(link, "drop", None)
    if fn is not None:
        try:
            fn(k, server)
        except Exception:
            k.report(None, "断开服务器连接")


def server(k, a, args, ctx):
    action = (pt.s(args, "action") or "").strip().lower()
    servers = model.cfg(k)["Servers"]
    name = (pt.s(args, "name") or "").strip()
    host = (pt.s(args, "host") or "").strip()
    user = (pt.s(args, "user") or "").strip()
    start_dir = (pt.s(args, "start_dir") or "").strip()
    port = pt.i(args, "port")

    if any(c.isspace() for c in host) or "@" in host or "/" in host:
        return fail("host 只写地址本身（IP 或域名），不要带用户名、端口或别的内容。", "地址格式不对")
    if port is not None and not 1 <= port <= 65535:
        return fail("port 要在 1 到 65535 之间。", "端口不对")
    if any(c.isspace() for c in user):
        return fail("user 里不能有空格。", "用户名不对")
    if start_dir and not start_dir.startswith("/"):
        return fail("start_dir 要写完整路径（以 / 开头）。", "路径不完整")

    def taken(wanted, except_):
        return any(x is not except_ and (x.get("Name") or "").strip().lower() == wanted.lower() for x in servers)
    events = [("servers-changed",)]

    if action == "add":
        if not name or not host:
            return fail("add 需要 name（名称）和 host（地址）。", "参数不完整")
        if taken(name, None):
            return fail(f"已经有一台叫「{name}」的服务器了，请换个名称，或者用 edit 修改它。", "服务器重名")
        added = model.new_server(name)
        added.update({"Host": host, "Port": port or 22, "User": user or "root", "StartDir": start_dir or "/"})
        return pt.change(k, a, ctx, f"想添加服务器「{name}」",
                         f"名称：{name}\n地址：{added['Host']}\n端口：{added['Port']}\n用户名：{added['User']}\n起始目录：{added['StartDir']}\n\n"
                         "只是把这几项记下来。登录密码或密钥要你自己到「设置 → 服务器」里填；它也不会被分配给任何 AI，要用的话由你在「AI 团队」里分配。",
                         lambda: servers.append(added),
                         f"已添加服务器「{name}」（{pt.server_summary(added)}）。还不能连接：登录密码或密钥需要用户自己到「设置 → 服务器」里填；"
                         "要让某个主体使用它，也需要用户在「AI 团队」里分配。请把这两件事告诉用户。", "已添加（登录信息待用户填写）", events)

    if action != "edit":
        return fail("action 只能是 add 或 edit。", "参数不对")
    wanted = (pt.s(args, "server") or "").strip()
    target = next((x for x in servers if (x.get("Name") or "").strip().lower() == wanted.lower()), None) if wanted else None
    if target is None:
        if not wanted:
            return fail("edit 需要 server：要修改的服务器现在的名称。", "没找到服务器")
        have = "、".join("「" + x.get("Name", "") + "」" for x in servers)
        return fail(f"没有名叫「{wanted}」的服务器。现有的：{have}。", "没找到服务器")
    if name and taken(name, target):
        return fail(f"已经有一台叫「{name}」的服务器了，请换个名称。", "服务器重名")

    old_port = target.get("Port") or 22
    new_name = name or target.get("Name", "")
    new_host = host or target.get("Host", "")
    new_port = port if port is not None else old_port
    new_user = user or target.get("User", "")
    new_dir = start_dir or target.get("StartDir", "")
    lines = []

    def compare(label, before, after):
        if str(before) != str(after):
            lines.append(f"{label}：{before}  →  {after}")
    compare("名称", target.get("Name", ""), new_name)
    compare("地址", target.get("Host", ""), new_host)
    compare("端口", old_port, new_port)
    compare("用户名", target.get("User", ""), new_user)
    compare("起始目录", target.get("StartDir", ""), new_dir)
    if not lines:
        return fail("给的内容和现在的一样，没有要改的。", "没有变化")

    # 改了连接到哪里、用谁登录：保存着的密码或密钥下次会用到新的地方去，要让用户看清楚
    moves = new_host != target.get("Host", "") or new_port != old_port or new_user != target.get("User", "")
    # 有主体对这台服务器完全放开了：改了账号或地址，放开照样算数，要说出来
    unasked = (["「" + x.get("Name", "") + "」" for x in model.agents(k) if tools_files.server_unconfirmed(k, x, target)]
               if moves else [])
    detail = "\n".join(lines)
    if moves:
        detail += ("\n\n注意：这会改变它连接到哪里、用谁登录。保存着的登录密码或密钥下次连接时会用在新的地址上；"
                   "请确认新地址确实是你自己的服务器。对方出示的身份指纹和以前确认的不一样时，工作台会拦住并提醒你。")
    if unasked:
        detail += (f"\n⚠ 你对{'、'.join(unasked)}完全放开了这台服务器，改好后照样算数：它们之后在这台服务器上改文件、运行命令，"
                   f"会以账号 {new_user} 的身份（连到 {new_host}:{new_port}）直接执行，不再问你。不想这样就拒绝，或者先到「AI 团队」里把它们改回逐条确认。")

    def apply():
        if moves:
            _drop_link(k, target)
        target.update({"Name": new_name, "Host": new_host, "Port": new_port, "User": new_user, "StartDir": new_dir})
    return pt.change(k, a, ctx, f"想修改服务器「{target.get('Name', '')}」的设置", detail, apply,
                     f"服务器的设置已修改：{'；'.join(lines)}。", "已修改服务器设置", events)
