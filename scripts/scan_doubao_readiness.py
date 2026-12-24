#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""豆包开放平台技能适配缺口扫描。

扫描一个或多个技能目录，报告每个技能距离「豆包独立技能」规范还差什么。
用于：批量改造前摸底、发布前确认无遗漏。

用法：
    python scan_doubao_readiness.py <技能目录或技能库根目录> [--json] [--only-issues]

退出码：
    0 = 全部合规
    1 = 存在不合规项
    2 = 环境或参数错误
"""

import argparse
import json
import os
import re
import sys

SKIP_DIRS = {'.git', '__pycache__', '.dbx', 'node_modules'}
SKIP_EXT = {'.pyc', '.pyo', '.tmp', '.log'}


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


def scan_skill(skill_dir):
    """扫描单个技能，返回结果字典。"""
    result = {
        'name': os.path.basename(skill_dir.rstrip('/\\')),
        'path': skill_dir,
        'issues': [],
        'warnings': [],
        'files': 0,
        'size_kb': 0.0,
        'has_cn_path': False,
        'slug': None,
        'version': None,
    }

    skill_md = os.path.join(skill_dir, 'SKILL.md')
    if not os.path.isfile(skill_md):
        result['issues'].append('缺少 SKILL.md')
        return result

    with open(skill_md, encoding='utf-8', errors='replace') as f:
        text = f.read()

    fm = parse_frontmatter(text)
    if fm is None:
        result['issues'].append('SKILL.md 缺少 YAML frontmatter')
        return result

    result['slug'] = fm.get('slug') or fm.get('name')
    result['version'] = fm.get('version')

    # name 必须 slug
    name = fm.get('name', '')
    if not name:
        result['issues'].append('frontmatter 缺 name')
    elif not re.match(r'^[a-z0-9][a-z0-9._-]*$', name):
        result['issues'].append('name 非合法 slug（当前：%s）' % name)

    if not fm.get('description'):
        result['issues'].append('frontmatter 缺 description')

    meta = fm.get('metadata')
    if not isinstance(meta, dict):
        result['issues'].append('缺 metadata 块')
    else:
        if not meta.get('display_name'):
            result['issues'].append('metadata 缺 display_name')
        if not meta.get('display_description'):
            result['issues'].append('metadata 缺 display_description')
        url = meta.get('privacyPolicyUrl', '')
        if not url:
            result['issues'].append('metadata 缺 privacyPolicyUrl')
        elif not url.startswith('https://'):
            result['issues'].append('privacyPolicyUrl 非 HTTPS（当前：%s）' % url)

    # 文件层检查
    total = 0
    for root, dirs, names in os.walk(skill_dir):
        dirs[:] = [d for d in dirs
                   if d not in SKIP_DIRS and not d.startswith('.') and not d.startswith('_')]
        for n in names:
            if n.startswith('.') or os.path.splitext(n)[1].lower() in SKIP_EXT:
                continue
            full = os.path.join(root, n)
            rel = os.path.relpath(full, skill_dir)
            result['files'] += 1
            try:
                sz = os.path.getsize(full)
            except OSError:
                continue
            total += sz
            if sz == 0:
                result['issues'].append('0 字节文件：%s' % rel.replace(os.sep, '/'))
            if re.search(r'[\u4e00-\u9fff]', rel):
                result['has_cn_path'] = True

    result['size_kb'] = round(total / 1024, 1)

    if result['has_cn_path']:
        result['warnings'].append('含中文路径，打包必须用 Python zipfile（右键压缩会乱码）')

    return result


def find_skill_dirs(root):
    """若 root 本身含 SKILL.md 则视为单技能；否则当作技能库遍历一级子目录。"""
    if os.path.isfile(os.path.join(root, 'SKILL.md')):
        return [root]
    dirs = []
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d)
        if os.path.isdir(p) and not d.startswith('.') and not d.startswith('_'):
            if os.path.isfile(os.path.join(p, 'SKILL.md')):
                dirs.append(p)
    return dirs


def main():
    configure_stdout()
    parser = argparse.ArgumentParser(description='豆包开放平台技能适配缺口扫描')
    parser.add_argument('path', help='技能目录或技能库根目录')
    parser.add_argument('--json', action='store_true', help='JSON 输出（供脚本消费）')
    parser.add_argument('--only-issues', action='store_true', help='只列出有缺口的技能')
    args = parser.parse_args()

    if not os.path.isdir(args.path):
        print("❌ 目录不存在：%s" % args.path)
        sys.exit(2)

    skill_dirs = find_skill_dirs(args.path)
    if not skill_dirs:
        print("❌ 未找到任何含 SKILL.md 的技能目录：%s" % args.path)
        sys.exit(2)

    results = [scan_skill(d) for d in skill_dirs]

    if args.json:
        # 输出前剔除内部路径，避免把本机结构泄漏到外部
        out = []
        for r in results:
            item = {k: v for k, v in r.items() if k != 'path'}
            out.append(item)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        sys.exit(1 if any(r['issues'] for r in results) else 0)

    if not args.only_issues:
        print("%-40s %-8s %-8s %-9s %-9s %s" % (
            '技能', 'slug', '版本', 'metadata', '隐私政策', '缺口数'))
        print('-' * 96)
        for r in results:
            meta_ok = not any('metadata' in i or 'display_' in i for i in r['issues'])
            priv_ok = not any('privacyPolicyUrl' in i for i in r['issues'])
            print("%-40s %-8s %-8s %-9s %-9s %d" % (
                r['name'][:39],
                'OK' if r['slug'] and not any('slug' in i for i in r['issues']) else '✗',
                r['version'] or '-',
                'OK' if meta_ok else '缺',
                'OK' if priv_ok else '缺',
                len(r['issues'])))

    bad = [r for r in results if r['issues']]
    if bad:
        print("\n=== 存在缺口的技能（%d / %d）===" % (len(bad), len(results)))
        for r in bad:
            print("\n■ %s" % r['name'])
            for i in r['issues']:
                print("   ✗ %s" % i)
            for w in r['warnings']:
                print("   ! %s" % w)
    else:
        print("\n✅ 全部 %d 个技能符合规范" % len(results))

    cn = [r for r in results if r['has_cn_path']]
    if cn:
        print("\n=== 含中文路径的技能（%d 个，打包须用 Python zipfile）===" % len(cn))
        print("   " + "、".join(r['name'] for r in cn))

    print("\n=== 汇总 ===")
    print("技能总数：%d" % len(results))
    print("完全合规：%d" % (len(results) - len(bad)))
    print("存在缺口：%d" % len(bad))
    print("含中文路径：%d" % len(cn))

    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
