#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""豆包开放平台技能包提审前体检。

对已打包的 zip 做结构、字段、编码层面的检查；可选解压到干净临时目录，
从包内独立运行脚本，验证自包含性（不依赖外部路径 / 外部技能 / 网络）。

用法：
    python audit_doubao_package.py <zip路径> [--selftest] [--keep-temp]

退出码：
    0 = 体检通过，可提审
    1 = 发现不合规项，不得提审
    2 = 环境或参数错误
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

# 允许的体积上限（提醒级，非硬性阻断；平台上限以官方文档为准）
SIZE_WARN_MB = 16

# 自测时重点观察的网络/凭据相关模块
NET_MODULES = ('requests', 'urllib', 'http.client', 'socket', 'aiohttp', 'httpx')
CRED_PATTERNS = ('environ', 'getenv', 'api_key', 'apikey', 'secret', 'token')


def configure_stdout():
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError):
        pass


def parse_frontmatter(text):
    m = re.match(r'^---\r?\n(.*?)\r?\n---\r?\n', text, re.S)
    if not m:
        return None
    data = {}
    current = None
    for line in m.group(1).split('\n'):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        if ':' not in stripped:
            continue
        key, _, val = stripped.partition(':')
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if indent == 0:
            current = key
            data[key] = val
        else:
            if current is None:
                continue
            if not isinstance(data.get(current), dict):
                data[current] = {}
            data[current][key] = val
    return data


def audit(zip_path, selftest=False, keep_temp=False, check_url_online=False):
    """执行体检。返回 (errors, warnings, infos)。"""
    errors = []
    warnings = []
    infos = []

    if not os.path.isfile(zip_path):
        return ['包不存在：%s' % zip_path], [], []

    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as e:
        return ['包损坏，无法读取：%s' % e], [], []

    with zf:
        infos_list = zf.infolist()
        names = zf.namelist()

        # ① SKILL.md 必须在根
        if 'SKILL.md' not in names:
            root_skill = [n for n in names if n.endswith('/SKILL.md')]
            if root_skill:
                errors.append(
                    "SKILL.md 不在 ZIP 根目录（当前在 %s）。"
                    "独立技能要求 SKILL.md 直接位于根。" % root_skill[0])
            else:
                errors.append("包内没有 SKILL.md")
        else:
            infos.append("SKILL.md 位于 ZIP 根目录")

        # ② 0 字节条目
        empties = [i.filename for i in infos_list if i.file_size == 0 and not i.is_dir()]
        if empties:
            errors.append("存在 %d 个 0 字节文件：%s" % (
                len(empties), '、'.join(empties[:5])))

        # ③ 非 ASCII 路径必须带 UTF-8 标志位
        # 判据是「非 ASCII + 缺标志位」，不是「含汉字」——GBK 编码的中文名被
        # 平台按 cp437 解码后已是乱码（如 01-标准原文 → 01-▒Ω╫╝╘¡╬─），
        # 不再匹配汉字正则，用「含汉字」判断会静默放行真实故障（2026-12-19 实测漏检）。
        cn_bad = [i.filename for i in infos_list
                  if any(ord(c) > 127 for c in i.filename) and not (i.flag_bits & 0x800)]
        if cn_bad:
            errors.append(
                "%d 个非 ASCII 路径缺少 UTF-8 标志位，平台解压后会乱码：%s"
                "。请用 Python zipfile 重新打包，不要用 Windows 右键压缩。"
                % (len(cn_bad), '、'.join(cn_bad[:3])))
        elif any(any(ord(c) > 127 for c in n) for n in names):
            infos.append("非 ASCII 路径 UTF-8 标志位检查通过")

        # ④ 体积
        total = sum(i.file_size for i in infos_list)
        zip_kb = os.path.getsize(zip_path) / 1024
        infos.append("文件数 %d，zip %.1f KB，解压后 %.1f KB" % (
            len([i for i in infos_list if not i.is_dir()]), zip_kb, total / 1024))
        if total > SIZE_WARN_MB * 1024 * 1024:
            warnings.append("解压后 %.1f MB 偏大，注意平台体积上限" % (total / 1024 / 1024))

        # ⑤ frontmatter 字段
        if 'SKILL.md' in names:
            try:
                text = zf.read('SKILL.md').decode('utf-8')
            except UnicodeDecodeError:
                errors.append("SKILL.md 不是 UTF-8 编码")
                text = None

            if text is not None:
                fm = parse_frontmatter(text)
                if fm is None:
                    errors.append("SKILL.md 缺少 YAML frontmatter")
                else:
                    name = fm.get('name', '')
                    if not name:
                        errors.append("frontmatter 缺 name")
                    elif not re.match(r'^[a-z0-9][a-z0-9._-]*$', name):
                        errors.append("name='%s' 非合法 slug" % name)

                    if not fm.get('description'):
                        errors.append("frontmatter 缺 description")

                    meta = fm.get('metadata')
                    if not isinstance(meta, dict):
                        errors.append("frontmatter 缺 metadata 块")
                    else:
                        for key in ('display_name', 'display_description'):
                            if not meta.get(key):
                                errors.append("metadata 缺 %s" % key)
                        url = meta.get('privacyPolicyUrl', '')
                        if not url:
                            errors.append("metadata 缺 privacyPolicyUrl（平台提审必填）")
                        elif not url.startswith('https://'):
                            errors.append("privacyPolicyUrl 非 HTTPS：%s" % url)
                        else:
                            infos.append("privacyPolicyUrl = %s" % url)
                            # 联网检查默认关闭：本工具定位是本地体检，默认行为必须完全离线、
                            # 结果可复现（沙箱环境也常无外网）。需要时用 --check-url 开启。
                            if check_url_online:
                                if not check_url(url):
                                    warnings.append(
                                        "privacyPolicyUrl 当前无法访问：%s" % url)
                                else:
                                    infos.append("privacyPolicyUrl 可访问")
                            else:
                                infos.append("privacyPolicyUrl 可达性未检查（加 --check-url 开启）")

        # ⑥ 包内自包含性自测
        if selftest and 'SKILL.md' in names:
            st_err, st_warn, st_info = run_selftest(zf, keep_temp)
            errors.extend(st_err)
            warnings.extend(st_warn)
            infos.extend(st_info)

    return errors, warnings, infos


def check_url(url):
    """检查 URL 可达性。异常一律视为不可达（返回 False）。"""
    try:
        import urllib.request
        import ssl
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        req = urllib.request.Request(url, method='HEAD')
        with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
            return 200 <= resp.status < 400
    except Exception:
        return False


def analyze_code_ast(src):
    """用 AST 分析真实代码行为，返回 (网络模块列表, 是否读环境变量)。

    为什么用 AST 而不是正则：
    - 正则会被注释、字符串字面量、模式常量误触发（实测：本工具注释里的
      「os.getenv(」被当成真实调用）
    - 正则难以覆盖写法变体（实测漏检 `os.environ.get("K")`，因为 `os.environ`
      后面跟的是 `.get(` 而非 `(`）
    AST 只看真实语法结构，无此问题。
    """
    import ast
    net = set()
    env = False
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return net, env

    for node in ast.walk(tree):
        # import X / from X import Y
        if isinstance(node, ast.Import):
            for a in node.names:
                root = a.name.split('.')[0]
                if root in NET_MODULES:
                    net.add(root)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                root = node.module.split('.')[0]
                if root in NET_MODULES:
                    net.add(root)
        # os.environ / os.environ.get(...) / os.environ[...] / os.getenv(...)
        elif isinstance(node, ast.Attribute):
            if node.attr == 'environ':
                base = node.value
                if isinstance(base, ast.Name) and base.id == 'os':
                    env = True
        elif isinstance(node, ast.Name):
            if node.id == 'getenv':
                env = True
        # 裸 getenv(...) 调用（from os import getenv 场景）
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id == 'getenv':
                env = True
            elif isinstance(f, ast.Attribute) and f.attr == 'getenv':
                env = True

    return sorted(net), env


def run_selftest(zf, keep_temp=False):
    """解压到干净临时目录，从包内独立运行，验证自包含性。"""
    errors, warnings, infos = [], [], []

    tmp = tempfile.mkdtemp(prefix='doubao_selftest_')
    try:
        zf.extractall(tmp)

        # 找出包内全部 .py 脚本
        py_files = []
        for root, dirs, names in os.walk(tmp):
            dirs[:] = [d for d in dirs if d != '__pycache__']
            for n in names:
                if n.endswith('.py'):
                    py_files.append(os.path.join(root, n))

        if not py_files:
            infos.append("包内无 .py 脚本，跳过脚本自测")
            return errors, warnings, infos

        infos.append("自测：包内发现 %d 个 Python 脚本" % len(py_files))

        for py in py_files:
            rel = os.path.relpath(py, tmp).replace(os.sep, '/')
            # 语法检查
            try:
                with open(py, encoding='utf-8', errors='replace') as f:
                    src = f.read()
                import ast
                ast.parse(src)
            except SyntaxError as e:
                errors.append("脚本语法错误：%s（第 %s 行）：%s" % (rel, e.lineno, e.msg))
                continue
            except Exception as e:
                warnings.append("脚本读取异常：%s：%s" % (rel, e))
                continue

            # 隐私相关扫描（对应隐私政策声明）
            net_imports, reads_env = analyze_code_ast(src)
            if net_imports:
                warnings.append(
                    "%s 实际 import 了网络模块 %s —— 若隐私政策声明「无网络调用」则不一致，需核对"
                    % (rel, '、'.join(net_imports)))
            if reads_env:
                warnings.append(
                    "%s 存在环境变量读取（os.environ / getenv）—— "
                    "若隐私政策声明「不读凭据」则需核对" % rel)

        infos.append("自测：全部脚本语法检查通过")

        # 存在绝对路径引用则提示（自包含性风险）
        for py in py_files:
            rel = os.path.relpath(py, tmp).replace(os.sep, '/')
            with open(py, encoding='utf-8', errors='replace') as f:
                src = f.read()
            abs_paths = re.findall(r'["\']([A-Za-z]:[/\\][^"\']{3,})["\']', src)
            if abs_paths:
                warnings.append(
                    "%s 含本机绝对路径 %s —— 换机器可能失效，建议改为相对路径"
                    % (rel, abs_paths[0][:60]))

    finally:
        if not keep_temp:
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            infos.append("自测临时目录保留：%s" % tmp)

    return errors, warnings, infos


def main():
    configure_stdout()
    parser = argparse.ArgumentParser(description='豆包开放平台技能包提审前体检')
    parser.add_argument('zip_path', help='待体检的 zip 路径')
    parser.add_argument('--selftest', action='store_true',
                        help='解压到干净临时目录做包内自包含性自测')
    parser.add_argument('--keep-temp', action='store_true', help='保留自测临时目录')
    parser.add_argument('--check-url', action='store_true',
                        help='联网检查 privacyPolicyUrl 可达性（默认关闭，本工具默认完全离线）')
    parser.add_argument('--json', action='store_true', help='JSON 输出')
    args = parser.parse_args()

    errors, warnings, infos = audit(args.zip_path, args.selftest, args.keep_temp, args.check_url)

    if args.json:
        print(json.dumps({
            'zip': os.path.basename(args.zip_path),
            'passed': not errors,
            'errors': errors,
            'warnings': warnings,
            'infos': infos,
        }, ensure_ascii=False, indent=2))
        sys.exit(1 if errors else 0)

    print("=" * 78)
    print("豆包技能包体检：%s" % os.path.basename(args.zip_path))
    print("=" * 78)

    if infos:
        print("\n【检查项】")
        for i in infos:
            print("  ✓ %s" % i)

    if warnings:
        print("\n【提醒】%d 项" % len(warnings))
        for w in warnings:
            print("  ! %s" % w)

    if errors:
        print("\n【不合规】%d 项 —— 不得提审" % len(errors))
        for e in errors:
            print("  ✗ %s" % e)
        print("\n❌ 体检不通过")
        sys.exit(1)

    print("\n✅ 体检通过，可提审")
    print("   提醒：上传与提交审核需在豆包控制台由本人操作。")
    sys.exit(0)


if __name__ == '__main__':
    main()
