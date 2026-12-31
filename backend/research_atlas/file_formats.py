"""Two-Stage Collision-Safe Scientific & Office File Format Registry (32 Canonical Families).

Maps all 347 active extensions + 1,512 extensionless scientific/engineering files + 0-count
common scientific formats (`.mat`, `.opj`, `.stl`, `.dwg`, `.seq`, `.rtf`, `.mlx`, `.dm3`, `.dm4`)
into 32 deterministic Format Families with zero prefix collisions (e.g., `In.pdf` -> `pdf`,
`Struers.pdf` -> `pdf`, `data.json` -> `config_structured`, `Structure_predict_model.pkl` -> `ml_checkpoint`).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

CANONICAL_32_FAMILIES: dict[str, dict[str, Any]] = {
    # 1-7: Office & Academic Publishing
    "pdf": {
        "badge": "PDF",
        "category": "document",
        "is_visual_thumb": True,
        "is_paginated": True,
        "description_cn": "PDF 学术文档与矢量排版图稿",
    },
    "word": {
        "badge": "WORD",
        "category": "document",
        "is_visual_thumb": True,
        "is_paginated": True,
        "description_cn": "Word 论文手稿与技术报告",
    },
    "excel": {
        "badge": "XLSX",
        "category": "spreadsheet",
        "is_visual_thumb": True,
        "is_paginated": True,
        "description_cn": "电子表格与多工作表实验台账",
    },
    "ppt": {
        "badge": "PPT",
        "category": "presentation",
        "is_visual_thumb": True,
        "is_paginated": True,
        "description_cn": "学术汇报与组会演示幻灯片",
    },
    "markdown_note": {
        "badge": "MD",
        "category": "document",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "Markdown 研究说明与技术笔记",
    },
    "latex_bib": {
        "badge": "TEX",
        "category": "document",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "LaTeX 源码与 BibTeX 参考文献条目",
    },
    "text_log": {
        "badge": "LOG",
        "category": "text",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "纯文本记录与运行计算日志",
    },
    # 8-18: Scientific Simulation, Instrumentation & Crystallography
    "comsol_mph": {
        "badge": "MPH",
        "category": "simulation",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "COMSOL 多物理场有限元仿真模型",
    },
    "origin_plot": {
        "badge": "OPJU",
        "category": "plot_project",
        "is_visual_thumb": True,
        "is_paginated": True,
        "description_cn": "OriginLab 科研绘图与数据拟合工程",
    },
    "microscopy_emd_ebsd": {
        "badge": "EMD",
        "category": "microscopy",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "电镜原始高维表征容器 (Velox / EBSD / Gatan)",
    },
    "aztec_eds": {
        "badge": "EDS",
        "category": "microscopy",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "Oxford AZtec 能谱与面分布分析工程",
    },
    "xrd_diffraction": {
        "badge": "XRD",
        "category": "diffraction",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "X 射线衍射谱与 Rietveld 精修文件",
    },
    "crystal_structure": {
        "badge": "CIF",
        "category": "atomistic",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "晶体学单胞与原子坐标结构 (CIF / POSCAR / STRU)",
    },
    "md_trajectory": {
        "badge": "LMP",
        "category": "atomistic",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "分子动力学轨迹、势函数与模拟输入 (LAMMPS)",
    },
    "dft_quantum": {
        "badge": "DFT",
        "category": "atomistic",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "第一性原理电子结构计算输入与波函数参数",
    },
    "tensor_array": {
        "badge": "NPZ",
        "category": "tensor",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "多维科学张量与分层数值场 (NumPy / HDF5 / MATLAB)",
    },
    "curve_table": {
        "badge": "CSV",
        "category": "data",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "实验采样曲线与数值矩阵表格",
    },
    "cad_3d": {
        "badge": "CAD",
        "category": "cad",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "三维机械夹具零件与几何交换模型 (SolidWorks / STEP)",
    },
    # 19-32: Code, Notebooks, Configs, Media & Archives
    "python": {
        "badge": "PY",
        "category": "code",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "Python 科学计算与数据处理脚本",
    },
    "jupyter": {
        "badge": "IPYNB",
        "category": "notebook",
        "is_visual_thumb": True,
        "is_paginated": True,
        "description_cn": "Jupyter 交互式计算笔记本",
    },
    "matlab": {
        "badge": "M",
        "category": "code",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "MATLAB 数值计算脚本与实时文档",
    },
    "cpp_cuda": {
        "badge": "C++",
        "category": "code",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "C / C++ / CUDA 高性能计算源码",
    },
    "web_ts_js": {
        "badge": "TS/HTML",
        "category": "code",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "Web 交互可视化与前端脚本",
    },
    "java_jvm": {
        "badge": "JAVA",
        "category": "code",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "Java 源码与 JVM 模块字节码",
    },
    "imagej_macro": {
        "badge": "IJM",
        "category": "microscopy",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "ImageJ / Fiji 显微图像宏脚本与伪彩色查找表",
    },
    "shell_script": {
        "badge": "SH",
        "category": "code",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "终端批处理、超算作业队列与构建脚本",
    },
    "config_structured": {
        "badge": "JSON",
        "category": "config",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "结构化参数配置与元数据清单",
    },
    "ml_checkpoint": {
        "badge": "ML",
        "category": "ml_weights",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "机器学习势函数与神经网络模型权重",
    },
    "sqlite_db": {
        "badge": "DB",
        "category": "database",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "本地关系型数据库快照",
    },
    "image_raster_vector": {
        "badge": "IMG",
        "category": "image",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "高清显微图像、排版组图与矢量图形",
    },
    "video_media": {
        "badge": "MP4",
        "category": "video",
        "is_visual_thumb": True,
        "is_paginated": False,
        "description_cn": "实验原位录屏与动力学演化动画视频",
    },
    "archive_bundle": {
        "badge": "ZIP",
        "category": "archive",
        "is_visual_thumb": False,
        "is_paginated": False,
        "description_cn": "压缩归档包与系统二进制组件",
    },
}

# Stage-1: Deterministic Standard Extension Map (checked FIRST to prevent any filename prefix collision!)
STAGE1_STANDARD_EXT_TO_FAMILY: dict[str, str] = {
    # 1. pdf
    ".pdf": "pdf",
    # 2. word
    ".docx": "word",
    ".doc": "word",
    ".rtf": "word",
    ".odt": "word",
    ".mht": "word",
    ".eml": "word",
    ".msg": "word",
    # 3. excel
    ".xlsx": "excel",
    ".xls": "excel",
    ".xlsm": "excel",
    ".xlsb": "excel",
    ".xlc": "excel",
    ".xlb": "excel",
    ".ods": "excel",
    # 4. ppt
    ".pptx": "ppt",
    ".ppt": "ppt",
    ".odp": "ppt",
    # 5. markdown_note
    ".md": "markdown_note",
    ".rst": "markdown_note",
    ".cff": "markdown_note",
    # 6. latex_bib
    ".tex": "latex_bib",
    ".bib": "latex_bib",
    ".ris": "latex_bib",
    ".csl": "latex_bib",
    ".clo": "latex_bib",
    ".toc": "latex_bib",
    ".pgf": "latex_bib",
    # 7. text_log
    ".txt": "text_log",
    ".log": "text_log",
    ".out": "text_log",
    ".err": "text_log",
    ".err1": "text_log",
    ".err2": "text_log",
    ".lis": "text_log",
    ".sum": "text_log",
    ".info": "text_log",
    ".status": "text_log",
    ".ok": "text_log",
    ".fail": "text_log",
    ".pid": "text_log",
    # 8. comsol_mph
    ".mph": "comsol_mph",
    ".mphbin": "comsol_mph",
    # 9. origin_plot
    ".opju": "origin_plot",
    ".opj": "origin_plot",
    ".oggu": "origin_plot",
    ".ogg": "origin_plot",
    ".otp": "origin_plot",
    # 10. microscopy_emd_ebsd
    ".emd": "microscopy_emd_ebsd",
    ".h5oina": "microscopy_emd_ebsd",
    ".dm3": "microscopy_emd_ebsd",
    ".dm4": "microscopy_emd_ebsd",
    ".dm5": "microscopy_emd_ebsd",
    ".seq": "microscopy_emd_ebsd",
    ".ctf": "microscopy_emd_ebsd",
    ".ang": "microscopy_emd_ebsd",
    ".osc": "microscopy_emd_ebsd",
    # 11. aztec_eds
    ".oipx": "aztec_eds",
    ".rpl": "aztec_eds",
    ".smh": "aztec_eds",
    ".cdt": "aztec_eds",
    ".cpi": "aztec_eds",
    # 12. xrd_diffraction
    ".xrdml": "xrd_diffraction",
    ".pcr": "xrd_diffraction",
    ".jip": "xrd_diffraction",
    ".raw": "xrd_diffraction",
    ".brml": "xrd_diffraction",
    ".uxd": "xrd_diffraction",
    ".mdi": "xrd_diffraction",
    ".dif": "xrd_diffraction",
    # 13. crystal_structure
    ".cif": "crystal_structure",
    ".vasp": "crystal_structure",
    ".poscar": "crystal_structure",
    ".stru": "crystal_structure",
    ".xyz": "crystal_structure",
    ".extxyz": "crystal_structure",
    ".pdb": "crystal_structure",
    ".pdbqt": "crystal_structure",
    ".sdf": "crystal_structure",
    ".mol": "crystal_structure",
    ".mol2": "crystal_structure",
    ".gro": "crystal_structure",
    ".cel": "crystal_structure",
    ".cry": "crystal_structure",
    ".pos": "crystal_structure",
    ".str": "crystal_structure",
    ".smi": "crystal_structure",
    # 14. md_trajectory
    ".lmp": "md_trajectory",
    ".lammpstrj": "md_trajectory",
    ".lammps": "md_trajectory",
    ".lammps_high": "md_trajectory",
    ".lam": "md_trajectory",
    ".traj": "md_trajectory",
    ".dump": "md_trajectory",
    ".restart": "md_trajectory",
    ".meam": "md_trajectory",
    ".meam_check": "md_trajectory",
    ".alloy": "md_trajectory",
    ".eam": "md_trajectory",
    ".spline": "md_trajectory",
    ".parm7": "md_trajectory",
    ".mdout": "md_trajectory",
    ".mden": "md_trajectory",
    ".mdfrc": "md_trajectory",
    ".mdc": "md_trajectory",
    ".mlmd": "md_trajectory",
    # 15. dft_quantum
    ".orb": "dft_quantum",
    ".upf": "dft_quantum",
    ".psp8": "dft_quantum",
    ".kpt": "dft_quantum",
    ".gaussianlog": "dft_quantum",
    ".gaussianfchk": "dft_quantum",
    ".fchk": "dft_quantum",
    ".wout": "dft_quantum",
    ".wannier90": "dft_quantum",
    ".amn": "dft_quantum",
    ".mmn": "dft_quantum",
    ".eig": "dft_quantum",
    ".pw2wan": "dft_quantum",
    ".tdb": "dft_quantum",
    ".hsd": "dft_quantum",
    ".scf": "dft_quantum",
    ".spout": "dft_quantum",
    ".ener": "dft_quantum",
    ".force": "dft_quantum",
    # 16. tensor_array
    ".npz": "tensor_array",
    ".npy": "tensor_array",
    ".mat": "tensor_array",
    ".h5": "tensor_array",
    ".hdf5": "tensor_array",
    ".nc": "tensor_array",
    # 17. curve_table
    ".csv": "curve_table",
    ".tsv": "curve_table",
    ".dat": "curve_table",
    ".xy": "curve_table",
    ".x_y": "curve_table",
    ".prn": "curve_table",
    ".jdx": "curve_table",
    # 18. cad_3d
    ".sldprt": "cad_3d",
    ".sldasm": "cad_3d",
    ".slddrw": "cad_3d",
    ".step": "cad_3d",
    ".stp": "cad_3d",
    ".stl": "cad_3d",
    ".dwg": "cad_3d",
    ".dxf": "cad_3d",
    ".x_t": "cad_3d",
    ".x_b": "cad_3d",
    ".iges": "cad_3d",
    ".igs": "cad_3d",
    ".svpj": "cad_3d",
    # 19. python
    ".py": "python",
    ".pyi": "python",
    ".pyc": "python",
    ".pyd": "python",
    ".pyz": "python",
    ".spec": "python",
    # 20. jupyter
    ".ipynb": "jupyter",
    # 21. matlab
    ".m": "matlab",
    ".mlx": "matlab",
    # 22. cpp_cuda
    ".cpp": "cpp_cuda",
    ".cc": "cpp_cuda",
    ".cxx": "cpp_cuda",
    ".c": "cpp_cuda",
    ".h": "cpp_cuda",
    ".hpp": "cpp_cuda",
    ".hh": "cpp_cuda",
    ".cu": "cpp_cuda",
    ".cuh": "cpp_cuda",
    ".for": "cpp_cuda",
    ".f90": "cpp_cuda",
    ".i": "cpp_cuda",
    ".cs": "cpp_cuda",
    ".go": "cpp_cuda",
    ".d": "cpp_cuda",
    # 23. web_ts_js
    ".ts": "web_ts_js",
    ".tsx": "web_ts_js",
    ".js": "web_ts_js",
    ".jsx": "web_ts_js",
    ".mjs": "web_ts_js",
    ".cjs": "web_ts_js",
    ".html": "web_ts_js",
    ".htm": "web_ts_js",
    ".css": "web_ts_js",
    ".url": "web_ts_js",
    # 24. java_jvm
    ".java": "java_jvm",
    ".class": "java_jvm",
    ".jar": "java_jvm",
    ".jmod": "java_jvm",
    ".groovy": "java_jvm",
    ".clj": "java_jvm",
    ".jsa": "java_jvm",
    # 25. imagej_macro
    ".ijm": "imagej_macro",
    ".bsh": "imagej_macro",
    ".lut": "imagej_macro",
    # 26. shell_script
    ".sh": "shell_script",
    ".bash": "shell_script",
    ".zsh": "shell_script",
    ".ps1": "shell_script",
    ".bat": "shell_script",
    ".cmd": "shell_script",
    ".sbatch": "shell_script",
    ".sge": "shell_script",
    ".cmake": "shell_script",
    ".smk": "shell_script",
    ".rb": "shell_script",
    # 27. config_structured
    ".json": "config_structured",
    ".jsonl": "config_structured",
    ".ndjson": "config_structured",
    ".yaml": "config_structured",
    ".yml": "config_structured",
    ".toml": "config_structured",
    ".ini": "config_structured",
    ".cfg": "config_structured",
    ".conf": "config_structured",
    ".xml": "config_structured",
    ".rels": "config_structured",
    ".xcu": "config_structured",
    ".xba": "config_structured",
    ".ui": "config_structured",
    ".properties": "config_structured",
    ".policy": "config_structured",
    ".security": "config_structured",
    ".lock": "config_structured",
    ".mplstyle": "config_structured",
    ".prj": "config_structured",
    ".template": "config_structured",
    ".tpl": "config_structured",
    ".example": "config_structured",
    ".local": "config_structured",
    ".pc": "config_structured",
    # 28. ml_checkpoint
    ".pth": "ml_checkpoint",
    ".pt": "ml_checkpoint",
    ".pb": "ml_checkpoint",
    ".pbtxt": "ml_checkpoint",
    ".pkl": "ml_checkpoint",
    ".onnx": "ml_checkpoint",
    ".safetensors": "ml_checkpoint",
    ".ckpt": "ml_checkpoint",
    ".pdiparams": "ml_checkpoint",
    ".model": "ml_checkpoint",
    # 29. sqlite_db
    ".sqlite": "sqlite_db",
    ".sqlite3": "sqlite_db",
    ".db": "sqlite_db",
    ".mdb": "sqlite_db",
    ".odb": "sqlite_db",
    ".dbf": "sqlite_db",
    ".dbt": "sqlite_db",
    # 30. image_raster_vector
    ".png": "image_raster_vector",
    ".tif": "image_raster_vector",
    ".tiff": "image_raster_vector",
    ".jpg": "image_raster_vector",
    ".jpeg": "image_raster_vector",
    ".svg": "image_raster_vector",
    ".svgfrag": "image_raster_vector",
    ".emf": "image_raster_vector",
    ".wmf": "image_raster_vector",
    ".psd": "image_raster_vector",
    ".bmp": "image_raster_vector",
    ".webp": "image_raster_vector",
    ".gif": "image_raster_vector",
    ".pic": "image_raster_vector",
    ".thm": "image_raster_vector",
    # 31. video_media
    ".mp4": "video_media",
    ".avi": "video_media",
    ".mov": "video_media",
    ".webm": "video_media",
    ".mkv": "video_media",
    # 32. archive_bundle (archives, packages & compiled binaries)
    ".zip": "archive_bundle",
    ".7z": "archive_bundle",
    ".rar": "archive_bundle",
    ".gz": "archive_bundle",
    ".xz": "archive_bundle",
    ".tar": "archive_bundle",
    ".tgz": "archive_bundle",
    ".bz2": "archive_bundle",
    ".whl": "archive_bundle",
    ".xpi": "archive_bundle",
    ".pkg": "archive_bundle",
    ".msi": "archive_bundle",
    ".pack": "archive_bundle",
    ".bau": "archive_bundle",
    ".dll": "archive_bundle",
    ".exe": "archive_bundle",
    ".lib": "archive_bundle",
    ".so": "archive_bundle",
    ".dylib": "archive_bundle",
    ".bin": "archive_bundle",
    ".blob": "archive_bundle",
    ".sym": "archive_bundle",
    ".ttf": "archive_bundle",
    ".otf": "archive_bundle",
    ".woff": "archive_bundle",
    ".woff2": "archive_bundle",
    ".lnk": "archive_bundle",
    ".hlp": "archive_bundle",
}

_RE_VASP_CRYSTAL_PREFIX = re.compile(r"^(?:poscar|contcar)(?:$|[_.\-0-9])", re.IGNORECASE)
_RE_VASP_TRAJ_PREFIX = re.compile(r"^(?:xdatcar)(?:$|[_.\-0-9])", re.IGNORECASE)
_RE_VASP_DFT_PREFIX = re.compile(
    r"^(?:incar|kpoints|outcar|oszicar|chgcar|chg|wavecar|potcar|doscar|eigenval|locpot|procar|ibzkpt)(?:$|[_.\-0-9])",
    re.IGNORECASE,
)
_RE_ABACUS_CRYSTAL_PREFIX = re.compile(r"^stru(?:$|[_.\-0-9])", re.IGNORECASE)
_RE_ABACUS_DFT_PREFIX = re.compile(r"^(?:input|kpt)(?:$|[_.\-0-9])", re.IGNORECASE)
_RE_DEEPMD_SET_NAMES = frozenset(
    {"coord", "box", "force", "energy", "virial", "type", "type.raw", "type_map.raw", "nopbc"}
)
_RE_BUILD_SHELL_PREFIX = re.compile(
    r"^(?:makefile|gnumakefile|cmakelists(?:\.txt)?|dockerfile|vagrantfile|justfile)(?:$|[_.\-])",
    re.IGNORECASE,
)
_RE_LEGAL_PREFIX = re.compile(
    r"^(?:license|licence|copying|notice|copyright|patents)(?:$|[_.\-])",
    re.IGNORECASE,
)
_RE_README_META_PREFIX = re.compile(
    r"^(?:readme|authors|contributors|changelog|history|news|todo|citation)(?:$|[_.\-])",
    re.IGNORECASE,
)
_PY_DIST_INFO_NAMES = frozenset({"record", "metadata", "wheel", "installer", "requested", "top_level"})


def _normalize_ext(ext: str | None, name: str) -> str:
    raw = (ext or "").strip().lower()
    if not raw and name and not name.startswith("."):
        suf = Path(name).suffix.lower()
        raw = suf
    if raw and not raw.startswith("."):
        raw = "." + raw
    return raw


def resolve_file_format(name: str, ext: str | None = None, rel_path: str = "") -> dict[str, Any]:
    """Deterministically resolve any corpus file into one of the 32 canonical Format Families."""
    nm = (name or Path(rel_path or "").name or "").strip()
    nm_low = nm.lower()
    rel_low = (rel_path or "").replace("\\", "/").lower()
    ext_l = _normalize_ext(ext, nm)

    family: str | None = None
    badge_override: str | None = None
    subkind: str | None = None

    # ------------------------------------------------------------------
    # Stage 1: Exact Standard Known Extension Match (Zero Prefix Collision!)
    # ------------------------------------------------------------------
    if ext_l in STAGE1_STANDARD_EXT_TO_FAMILY:
        family = STAGE1_STANDARD_EXT_TO_FAMILY[ext_l]
        # Disambiguate `.raw`: DeePMD `type.raw` / `coord.raw` vs Bruker XRD / EDS `.raw`
        if ext_l == ".raw":
            if nm_low in ("type.raw", "type_map.raw", "coord.raw", "box.raw", "force.raw", "energy.raw", "virial.raw") or "/deepmd" in rel_low or "/dpdata/" in rel_low:
                family = "tensor_array"
                badge_override = "RAW"
        elif ext_l in (".dll", ".exe", ".lib", ".so", ".dylib", ".bin", ".sym"):
            badge_override = ext_l.lstrip(".").upper()[:4] or "BIN"
            subkind = "binary_exec"
        elif ext_l in (".ttf", ".otf", ".woff", ".woff2"):
            badge_override = "FONT"
            subkind = "font_binary"
        elif (nm_low.startswith("data.") or nm_low.startswith("in.")) and ext_l in (".cu", ".c", ".f", ".m", ".s") and (
            "lammps" in rel_low or "/md/" in rel_low or "/md-" in rel_low or "/md " in rel_low
        ):
            family = "md_trajectory"
            badge_override = "LMP-DAT" if nm_low.startswith("data.") else "LAMMPS"

    # ------------------------------------------------------------------
    # Stage 2: Scientific Prefix / Pseudo-Extension / Extensionless Families
    # ------------------------------------------------------------------
    if family is None:
        if _RE_VASP_CRYSTAL_PREFIX.match(nm_low):
            family = "crystal_structure"
            badge_override = "POSCAR" if nm_low.startswith("poscar") else "CONTCAR"
        elif _RE_VASP_TRAJ_PREFIX.match(nm_low) or nm_low == "movement":
            family = "md_trajectory"
            badge_override = "XDATCAR" if nm_low.startswith("xdatcar") else "MD"
        elif _RE_VASP_DFT_PREFIX.match(nm_low):
            family = "dft_quantum"
            badge_override = re.split(r"[_.\-]", nm.upper())[0][:7] or "VASP"
        elif _RE_ABACUS_CRYSTAL_PREFIX.match(nm_low):
            family = "crystal_structure"
            badge_override = "STRU"
        elif _RE_ABACUS_DFT_PREFIX.match(nm_low):
            family = "dft_quantum"
            badge_override = "INPUT" if nm_low.startswith("input") else "KPT"
        elif nm_low.startswith("in.") or ext_l == ".in" or ext_l == ".inp":
            # Distinguish LAMMPS `in.*` vs DFT/Quantum Espresso/ABACUS `.in`/`.inp`
            if nm_low.startswith("in.") or "lammps" in rel_low or "/md " in rel_low or "/md-" in rel_low:
                family = "md_trajectory"
                badge_override = "LAMMPS"
            else:
                family = "dft_quantum"
                badge_override = "INP"
        elif nm_low.startswith("log.") or ".log." in nm_low or nm_low.startswith("running_"):
            if "lammps" in nm_low or "lammps" in rel_low:
                family = "md_trajectory"
                badge_override = "LMP-LOG"
            elif "abacus" in rel_low or "vasp" in rel_low or "dft" in rel_low:
                family = "dft_quantum"
                badge_override = "DFT-LOG"
            else:
                family = "text_log"
                badge_override = "LOG"
        elif nm_low.startswith("data.") or ext_l == ".data":
            family = "md_trajectory"
            badge_override = "LMP-DAT"
        elif nm_low in _RE_DEEPMD_SET_NAMES or "/set.0" in rel_low:
            family = "tensor_array"
            badge_override = "DP-SET"
        elif _RE_BUILD_SHELL_PREFIX.match(nm_low):
            family = "shell_script"
            badge_override = "DOCKER" if nm_low.startswith("docker") else "MAKE"
        elif _RE_LEGAL_PREFIX.match(nm_low) or "license" in ext_l or ext_l in (".gpl2", ".gax_bsd", ".gnu"):
            family = "markdown_note"
            badge_override = "LICENSE"
            subkind = "license"
        elif _RE_README_META_PREFIX.match(nm_low):
            family = "markdown_note"
            badge_override = "README"
        elif nm_low in _PY_DIST_INFO_NAMES or ".dist-info/" in rel_low or ".egg-info/" in rel_low:
            family = "config_structured"
            badge_override = "PKG"
        elif nm.startswith("."):
            # Dotfiles (.gitignore, .clang-format, .flake8, .dockerignore, .python-version, etc.)
            family = "config_structured"
            badge_override = "DOT"
        elif "/cmap/" in rel_low or "/poppler/" in rel_low:
            family = "config_structured"
            badge_override = "CMAP"
        elif any(k in rel_low for k in ("/poscars/", "/vasp", "/abacus", "/pwscf", "/orca/", "/gaussian", "/wannier", "/siesta/")):
            family = "dft_quantum"
            badge_override = (ext_l.lstrip(".").upper()[:6] if ext_l else "DFT") or "DFT"
        elif any(k in rel_low for k in ("/lammps", "/deepmd", "/dpdata/")):
            family = "md_trajectory"
            badge_override = (ext_l.lstrip(".").upper()[:6] if ext_l else "MD") or "MD"
        elif nm_low in ("modules", "classes") or "/jre/" in rel_low or "/jdk" in rel_low or "win64/" in rel_low:
            family = "java_jvm" if ("java" in rel_low or "jre" in rel_low or "jdk" in rel_low) else "archive_bundle"
            badge_override = "JVM" if family == "java_jvm" else "BIN"
        elif ext_l in (".0", ".1", ".2", ".3", ".bk", ".dup", ".tmp", ".recovery", ".replace"):
            family = "text_log"
            badge_override = ext_l.lstrip(".").upper()[:4] or "BAK"
        else:
            # Long-tail corpus config/resource/data extensions
            family = "config_structured" if ext_l else "archive_bundle"
            badge_override = (ext_l.lstrip(".").upper()[:6] if ext_l else (nm[:6].upper() or "FILE"))

    spec = CANONICAL_32_FAMILIES[family]
    default_badge = (
        ext_l.lstrip(".").upper()[:6]
        if (ext_l and len(ext_l) <= 6 and ext_l in STAGE1_STANDARD_EXT_TO_FAMILY)
        else spec["badge"]
    )
    return {
        "family": family,
        "badge": badge_override or default_badge or spec["badge"],
        "category": subkind or spec["category"],
        "is_visual_thumb": bool(spec["is_visual_thumb"]),
        "is_paginated": bool(spec["is_paginated"]),
        "description_cn": spec["description_cn"],
    }
