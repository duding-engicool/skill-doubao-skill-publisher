#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""豆包开放平台「独立技能」打包工具。

独立技能规范：SKILL.md 必须位于 ZIP 根目录（不是套一层技能名目录）。

与 SkillHub 打包（skillhub_pack.py）的关键差异：
    skillhub_pack.py 的 arcname 相对「技能父目录」计算 → 包内带一层 技能名/
    本工具的 arcname 相对「技能根目录」计算     → SKILL.md 直接在 ZIP 根

为什么必须用本工具、不能用 Windows 右键压缩：
    右键「发送到压缩文件夹」不写 UTF-8 标志位（flag_bits 0x800），
    含中文的路径在平台解压后全部乱码（如 01-标准原文 → 01-▒Ω╫╝╘¡╬─），
    内置标准原文等资源直接失效。Python zipfile 对非 ASCII 文件名自动置位。

用法：
    python pack_doubao_skill.py <技能目录> [--out <输出目录>] [--name <包名>]

退出码：
    0 = 打包成功
    1 = 校验失败（缺 SKILL.md / 0 字节文件 / frontmatter 不合规）
    2 = 环境或参数错误
"""

import argparse
import os
import re
import sys
import zipfile

# 打包时跳过的目录名
SKIP_DIRS = {'.git', '__pycache__', '.dbx', '.idea', '.vscode', 'node_modules'}
# 打包时跳过的扩展名
SKIP_EXT = {'.pyc', '.pyo', '.tmp', '.log', '.swp', '.bak'}


def configure_stdout():
    """Windows 控制台默认 GBK，中文输出会抛 UnicodeEncodeError。"""
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError):
        pass


def parse_frontmatter(text):
    """解析 SKILL.md 的 YAML frontmatter（不引入 yaml 依赖）。

    只解析本工具关心的字段：顶层标量 + metadata 下的缩进标量。
    """
    m = re.match(r'^---\r?\n(.*?)\r?\n---\r?\n', text, re.S)
    if not m:
        return None, None
    block = m.group(1)
    data = {}
    current = None
    for line in block.split('\n'):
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
    return data, block


def validate(skill_dir, files):
    """打包前校验。返回 (errors, warnings, frontmatter)。"""
    errors = []
    warnings = []

    skill_md = os.path.join(skill_dir, 'SKILL.md')
    if not os.path.isfile(skill_md):
        errors.append("缺少 SKILL.md（独立技能要求 SKILL.md 位于技能根目录）")
        return errors, warnings, None

    with open(skill_md, encoding='utf-8', errors='replace') as f:
        text = f.read()

    fm, _ = parse_frontmatter(text)
    if fm is None:
        errors.append("SKILL.md 缺少 YAML frontmatter（以 --- 开头）")
        return errors, warnings, None

    # name 必须是 slug
    name = fm.get('name', '')
    if not name:
        errors.append("frontmatter 缺少 name 字段")
    elif not re.match(r'^[a-z0-9][a-z0-9._-]*$', name):
        errors.append(
            "name='%s' 不是合法 slug（小写字母/数字/点/下划线/连字符，且以字母或数字开头）。"
            "中文名应放在 displayName 与 metadata.display_name" % name)

    if not fm.get('description'):
        errors.append("frontmatter 缺少 description 字段")

    meta = fm.get('metadata')
    if not isinstance(meta, dict):
        errors.append("frontmatter 缺少 metadata 块（需含 display_name / display_description / privacyPolicyUrl）")
    else:
        for key in ('display_name', 'display_description'):
            if not meta.get(key):
                errors.append("metadata 缺少 %s 字段" % key)
        url = meta.get('privacyPolicyUrl', '')
        if not url:
            errors.append("metadata 缺少 privacyPolicyUrl 字段（平台提审必填）")
        elif not url.startswith('https://'):
            errors.append("metadata.privacyPolicyUrl 必须是 HTTPS 链接，当前为：%s" % url)

    # 0 字节闸门（血泪：zipfile 对空文件不报错，静默打成 0 字节条目）
    for f in files:
        if os.path.getsize(f) == 0:
            errors.append("0 字节文件，禁止打包：%s" % os.path.relpath(f, skill_dir))

    # 体积与文件数提醒（平台上限以官方文档为准，此处仅作合理性提醒）
    total = sum(os.path.getsize(f) for f in files)
    if total > 16 * 1024 * 1024:
        warnings.append("解压后总体积 %.1f MB 偏大，注意平台体积上限" % (total / 1024 / 1024))

    # SkillHub 专用元数据提醒
    if os.path.isfile(os.path.join(skill_dir, '_meta.json')):
        warnings.append("存在 _meta.json（SkillHub 专用元数据），豆包侧无用但不影响")

    return errors, warnings, fm


def collect_files(skill_dir):
    """收集待打包文件，跳过开发产物与隐藏文件。"""
    files = []
    for root, dirs, names in os.walk(skill_dir):
        # 跳过隐藏目录与下划线开头目录（_testdata / _backup_* 等开发产物）
        dirs[:] = [d for d in dirs
                   if d not in SKIP_DIRS and not d.startswith('.') and not d.startswith('_')]
        for n in names:
            if n.startswith('.'):
                continue
            if os.path.splitext(n)[1].lower() in SKIP_EXT:
                continue
            files.append(os.path.join(root, n))
    return sorted(files)


def pack(skill_dir, out_dir=None, zip_name=None):
    """打包技能目录为豆包独立技能 ZIP。返回 zip 路径或 None。"""
    skill_dir = os.path.abspath(skill_dir)
    if not os.path.isdir(skill_dir):
        print("❌ 目录不存在：%s" % skill_dir)
        return None, 2

    files = collect_files(skill_dir)
    if not files:
        print("❌ 目录内没有可打包的文件：%s" % skill_dir)
        return None, 2

    errors, warnings, fm = validate(skill_dir, files)
    if errors:
        print("❌ 校验失败（%d 项）：" % len(errors))
        for e in errors:
            print("   - %s" % e)
        return None, 1
    if warnings:
        print("⚠️  提醒（%d 项）：" % len(warnings))
        for w in warnings:
            print("   - %s" % w)

    slug = fm.get('slug') or fm.get('name') or os.path.basename(skill_dir)
    version = fm.get('version') or '1.0.0'
    if not zip_name:
        zip_name = "%s-v%s-doubao.zip" % (slug, version)
    if out_dir is None:
        out_dir = os.path.dirname(skill_dir) or '.'
    os.makedirs(out_dir, exist_ok=True)
    zip_path = os.path.join(out_dir, zip_name)

    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            # 关键：相对「技能根」计算 → SKILL.md 落在 ZIP 根
            arc = os.path.relpath(f, skill_dir).replace(os.sep, '/')
            zf.write(f, arc)

    size_kb = os.path.getsize(zip_path) / 1024
    print("✅ 打包完成：%s" % zip_path)
    print("   文件数：%d　大小：%.1f KB" % (len(files), size_kb))

    # 打包后立即回读验证，防止"打出来了但结构不对"
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        if 'SKILL.md' not in names:
            print("❌ 严重：包内 SKILL.md 不在根目录，打包逻辑异常")
            return None, 1
        # 判据是「非 ASCII + 缺标志位」，不是「含汉字」——GBK 中文名被按 cp437
        # 解码后已是乱码，不再匹配汉字正则，用「含汉字」判断会漏检（2026-12-19 实测）。
        cn_bad = [n for n in names
                  if any(ord(c) > 127 for c in n)
                  and not (zf.getinfo(n).flag_bits & 0x800)]
        if cn_bad:
            print("❌ 严重：以下中文路径缺少 UTF-8 标志位：")
            for n in cn_bad:
                print("   - %s" % n)
            return None, 1

    print("   ✓ SKILL.md 位于 ZIP 根目录")
    print("   ✓ 中文路径 UTF-8 标志位检查通过")
    print("\n📎 可上传至豆包开放平台控制台「创建技能」。")
    return zip_path, 0


def main():
    configure_stdout()
    parser = argparse.ArgumentParser(
        description='豆包开放平台「独立技能」打包工具（SKILL.md 位于 ZIP 根目录）')
    parser.add_argument('skill_dir', help='技能目录（内含 SKILL.md）')
    parser.add_argument('--out', help='输出目录（默认技能父目录）')
    parser.add_argument('--name', help='自定义 zip 文件名')
    args = parser.parse_args()

    _, code = pack(args.skill_dir, args.out, args.name)
    sys.exit(code)


if __name__ == '__main__':
    main()
