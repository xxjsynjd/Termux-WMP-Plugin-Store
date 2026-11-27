import os
import json
import hashlib
import zipfile
import io
import tomllib

PLUGINS_SRC_DIR = "plugins"
COMPONENT = "main"
DIST = "termux-main"
ARCH = "all"
POOL_DIR = os.path.join("pool", COMPONENT)
DIST_DIR = os.path.join("dists", DIST, COMPONENT, f"binary-{ARCH}")
OUTPUT_JSON = "Packages.json"
MAGIC_HEADER = b'TWMP'
STANDARD_ZIP_HEADER = b'PK\x03\x04'

# 打包时排除的缓存 / 备份 / 日志等垃圾文件
EXCLUDE_SUFFIX = (".pyc", ".pyo", ".bak", ".wvwhl", ".whl", ".log")


def _hash_file(path):
    with open(path, "rb") as f:
        data = f.read()
    return len(data), hashlib.md5(data).hexdigest(), hashlib.sha256(data).hexdigest()


def build_and_archive_plugin(source_dir):
    toml_path = os.path.join(source_dir, "twmpxpem-project.toml")
    if not os.path.exists(toml_path):
        return None

    with open(toml_path, "rb") as f:
        config = tomllib.load(f)

    proj = config.get("project", {})
    pkg_name = proj.get("name")
    version = proj.get("version", "0.0.0")

    if not pkg_name:
        return None

    # 内存打包（剔除构建垃圾与隐藏文件）
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(source_dir):
            if "__pycache__" in root:
                continue
            for file in files:
                if file.startswith("."):
                    continue
                if file.lower().endswith(EXCLUDE_SUFFIX):
                    continue
                file_path = os.path.join(root, file)
                arcname = os.path.relpath(file_path, source_dir)
                zf.write(file_path, arcname)

    # TWMP 加壳
    zip_data = zip_buffer.getvalue()
    if zip_data.startswith(STANDARD_ZIP_HEADER):
        final_wvwhl_data = MAGIC_HEADER + zip_data[4:]
    else:
        final_wvwhl_data = zip_data

    # 归档到 Debian pool: pool/<component>/<首字母>/<name>/
    first_letter = pkg_name[0].lower() if pkg_name[0].isalpha() else "0"
    target_dir = os.path.join(POOL_DIR, first_letter, pkg_name)
    os.makedirs(target_dir, exist_ok=True)

    new_filename = f"{pkg_name}_{version}_{ARCH}.wvwhl"
    target_path = os.path.join(target_dir, new_filename)

    with open(target_path, 'wb') as f:
        f.write(final_wvwhl_data)

    size, md5, sha = _hash_file(target_path)

    deps = proj.get("dependencies", [])
    if isinstance(deps, str):
        deps = [d.strip() for d in deps.split(",") if d.strip()]

    print(f"[+] 自动打包并加壳: {target_path}")
    return {
        "name": pkg_name,
        "version": version,
        "category": proj.get("category", "default"),
        "description": proj.get("description", "暂无描述"),
        "author": proj.get("author", "匿名开发者"),
        "depends": deps,
        "filename": new_filename,
        "path": target_path.replace("\\", "/"),
        "size": size,
        "md5sum": md5,
        "sha256": sha,
    }


def write_packages_text(packages):
    """生成 Debian 纯文本 Packages 索引（dists/<dist>/<comp>/binary-<arch>/Packages）。"""
    os.makedirs(DIST_DIR, exist_ok=True)
    blocks = []
    for p in packages:
        dep_str = ", ".join(p["depends"])
        lines = [
            f"Package: {p['name']}",
            f"Version: {p['version']}",
            f"Architecture: {ARCH}",
            f"Section: {p['category']}",
        ]
        if dep_str:
            lines.append(f"Depends: {dep_str}")
        lines += [
            f"Maintainer: {p['author']}",
            f"Filename: {p['path']}",
            f"Size: {p['size']}",
            f"MD5sum: {p['md5sum']}",
            f"SHA256: {p['sha256']}",
            f"Description: {p['description']}",
        ]
        blocks.append("\n".join(lines))

    packages_path = os.path.join(DIST_DIR, "Packages")
    with open(packages_path, "w", encoding="utf-8") as f:
        f.write("\n\n".join(blocks) + "\n")
    return packages_path


def _release_block(entries):
    """entries: [(relpath, size, md5, sha256), ...]"""
    out = ["MD5sum:"]
    for rel, size, md5, _ in entries:
        out.append(f" {md5} {size} {rel}")
    out.append("SHA256:")
    for rel, size, _, sha in entries:
        out.append(f" {sha} {size} {rel}")
    return "\n".join(out)


def write_releases(packages_path):
    """生成 binary-all/Release 与 dist 级 Release 校验清单。"""
    size, md5, sha = _hash_file(packages_path)

    header = [
        "Origin: xxjsynjd",
        "Label: TWMXPEM Plugin Store",
        f"Suite: {DIST}",
        f"Component: {COMPONENT}",
        f"Architecture: {ARCH}",
        "Description: TWMXPEM official plugin store - main component, all architecture",
    ]

    # 组件级 Release: dists/<dist>/<comp>/binary-<arch>/Release
    binary_rel_entries = [(os.path.relpath(packages_path, DIST_DIR), size, md5, sha)]
    with open(os.path.join(DIST_DIR, "Release"), "w", encoding="utf-8") as f:
        f.write("\n".join(header) + "\n" + _release_block(binary_rel_entries) + "\n")

    # dist 级 Release: dists/<dist>/Release
    dist_release_dir = os.path.join("dists", DIST)
    os.makedirs(dist_release_dir, exist_ok=True)
    dist_rel_entries = [(os.path.relpath(packages_path, dist_release_dir), size, md5, sha)]
    with open(os.path.join(dist_release_dir, "Release"), "w", encoding="utf-8") as f:
        f.write("\n".join(header) + "\n" + _release_block(dist_rel_entries) + "\n")


def main():
    packages = []
    os.makedirs(POOL_DIR, exist_ok=True)
    os.makedirs(PLUGINS_SRC_DIR, exist_ok=True)

    for item in os.listdir(PLUGINS_SRC_DIR):
        source_dir = os.path.join(PLUGINS_SRC_DIR, item)
        if os.path.isdir(source_dir):
            pkg_info = build_and_archive_plugin(source_dir)
            if pkg_info:
                packages.append(pkg_info)

    # 1) 网页前端索引（JSON，字段保持原契约）
    json_packages = [{k: v for k, v in p.items() if k in (
        "name", "version", "category", "description", "author", "filename", "path"
    )} for p in packages]
    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump({"packages": json_packages}, f, indent=4, ensure_ascii=False)

    # 2) Debian 纯文本 Packages + Release 校验清单
    packages_path = write_packages_text(packages)
    write_releases(packages_path)

    print(f"✅ 成功生成 {OUTPUT_JSON} 与 Debian 索引，共收录 {len(packages)} 个插件。")


if __name__ == "__main__":
    main()
