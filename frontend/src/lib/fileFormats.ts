/**
 * Two-Stage Collision-Safe Scientific & General File Format Registry.
 *
 * Stage 1 matches known standard file extensions FIRST (so `In.pdf` -> `pdf`,
 * `Struers.pdf` -> `pdf`, `data.json` -> `config_structured`, never colliding
 * with LAMMPS `in.*` or ABACUS `STRU*` prefix rules).
 *
 * Stage 2 matches extensionless & scientific prefix / pseudo-extension files
 * (`POSCAR*`, `CONTCAR*`, `INCAR*`, `KPOINTS*`, `OUTCAR*`, `OSZICAR*`, `CHGCAR*`,
 * `WAVECAR*`, `POTCAR*`, `XDATCAR*`, `STRU*`, `INPUT*`, `KPT*`, LAMMPS `in.*` /
 * `log.*` / `data.*`, DeePMD `type.raw` / `coord` / `box`, `Makefile*`,
 * `CMakeLists.txt`, `Dockerfile*`, `LICENSE*`, `README*`, Python wheel
 * `RECORD`/`METADATA`/`WHEEL`, and dotfiles).
 */

export type FileFormatFamily =
  | "pdf"
  | "word"
  | "excel"
  | "ppt"
  | "markdown_note"
  | "latex_bib"
  | "text_log"
  | "comsol_mph"
  | "origin_plot"
  | "microscopy_emd_ebsd"
  | "aztec_eds"
  | "xrd_diffraction"
  | "crystal_structure"
  | "md_trajectory"
  | "dft_quantum"
  | "tensor_array"
  | "curve_table"
  | "cad_3d"
  | "python"
  | "jupyter"
  | "matlab"
  | "cpp_cuda"
  | "web_ts_js"
  | "java_jvm"
  | "imagej_macro"
  | "shell_script"
  | "config_structured"
  | "ml_checkpoint"
  | "sqlite_db"
  | "image_raster_vector"
  | "video_media"
  | "archive_bundle"
  | "binary_exec";

export interface FormatFamilyMeta {
  family: FileFormatFamily;
  shortTag: string;
  labelZh: string;
  accentColor: string;
  tintColor: string;
  isVisualThumb: boolean;
  isPaginated: boolean;
}

export interface ResolvedFileFormat extends FormatFamilyMeta {
  normalizedExt: string;
  isBinaryExec: boolean;
}

export const FORMAT_FAMILY_META: Record<FileFormatFamily, FormatFamilyMeta> = {
  pdf: {
    family: "pdf",
    shortTag: "PDF",
    labelZh: "PDF 论文与文档",
    accentColor: "#e11d48",
    tintColor: "rgba(225, 29, 72, 0.14)",
    isVisualThumb: true,
    isPaginated: true,
  },
  word: {
    family: "word",
    shortTag: "DOC",
    labelZh: "Word 手稿文档",
    accentColor: "#2563eb",
    tintColor: "rgba(37, 99, 235, 0.14)",
    isVisualThumb: true,
    isPaginated: true,
  },
  excel: {
    family: "excel",
    shortTag: "XLS",
    labelZh: "电子表格工作簿",
    accentColor: "#16a34a",
    tintColor: "rgba(22, 163, 74, 0.14)",
    isVisualThumb: true,
    isPaginated: true,
  },
  ppt: {
    family: "ppt",
    shortTag: "PPT",
    labelZh: "演示幻灯片",
    accentColor: "#ea580c",
    tintColor: "rgba(234, 88, 12, 0.15)",
    isVisualThumb: true,
    isPaginated: true,
  },
  markdown_note: {
    family: "markdown_note",
    shortTag: "MD",
    labelZh: "Markdown 说明笔记",
    accentColor: "#0284c7",
    tintColor: "rgba(2, 132, 199, 0.14)",
    isVisualThumb: false,
    isPaginated: false,
  },
  latex_bib: {
    family: "latex_bib",
    shortTag: "TEX",
    labelZh: "LaTeX 排版与文献库",
    accentColor: "#0f766e",
    tintColor: "rgba(15, 118, 110, 0.14)",
    isVisualThumb: false,
    isPaginated: false,
  },
  text_log: {
    family: "text_log",
    shortTag: "TXT",
    labelZh: "纯文本与运行日志",
    accentColor: "#64748b",
    tintColor: "rgba(100, 116, 139, 0.14)",
    isVisualThumb: false,
    isPaginated: false,
  },
  comsol_mph: {
    family: "comsol_mph",
    shortTag: "MPH",
    labelZh: "COMSOL 有限元模型",
    accentColor: "#0891b2",
    tintColor: "rgba(8, 145, 178, 0.16)",
    isVisualThumb: true,
    isPaginated: false,
  },
  origin_plot: {
    family: "origin_plot",
    shortTag: "OPJ",
    labelZh: "Origin 科研绘图工程",
    accentColor: "#f97316",
    tintColor: "rgba(249, 115, 22, 0.15)",
    isVisualThumb: true,
    isPaginated: true,
  },
  microscopy_emd_ebsd: {
    family: "microscopy_emd_ebsd",
    shortTag: "EMD",
    labelZh: "电镜与 EBSD 原始数据",
    accentColor: "#10b981",
    tintColor: "rgba(16, 185, 129, 0.15)",
    isVisualThumb: true,
    isPaginated: false,
  },
  aztec_eds: {
    family: "aztec_eds",
    shortTag: "EDS",
    labelZh: "AZtec 能谱与面扫工程",
    accentColor: "#06b6d4",
    tintColor: "rgba(6, 182, 212, 0.15)",
    isVisualThumb: true,
    isPaginated: false,
  },
  xrd_diffraction: {
    family: "xrd_diffraction",
    shortTag: "XRD",
    labelZh: "X 射线衍射谱与精修",
    accentColor: "#8b5cf6",
    tintColor: "rgba(139, 92, 246, 0.15)",
    isVisualThumb: true,
    isPaginated: false,
  },
  crystal_structure: {
    family: "crystal_structure",
    shortTag: "CIF",
    labelZh: "晶体胞与原子结构",
    accentColor: "#14b8a6",
    tintColor: "rgba(20, 184, 166, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  md_trajectory: {
    family: "md_trajectory",
    shortTag: "LMP",
    labelZh: "分子动力学轨迹与势函数",
    accentColor: "#f59e0b",
    tintColor: "rgba(245, 158, 11, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  dft_quantum: {
    family: "dft_quantum",
    shortTag: "DFT",
    labelZh: "第一性原理计算文件",
    accentColor: "#6366f1",
    tintColor: "rgba(99, 102, 241, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  tensor_array: {
    family: "tensor_array",
    shortTag: "NPZ",
    labelZh: "多维数组与科学张量",
    accentColor: "#0ea5e9",
    tintColor: "rgba(14, 165, 233, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  curve_table: {
    family: "curve_table",
    shortTag: "CSV",
    labelZh: "实验测量曲线与数据表",
    accentColor: "#0d9488",
    tintColor: "rgba(13, 148, 136, 0.15)",
    isVisualThumb: true,
    isPaginated: false,
  },
  cad_3d: {
    family: "cad_3d",
    shortTag: "CAD",
    labelZh: "三维 CAD 零件与网格",
    accentColor: "#3b82f6",
    tintColor: "rgba(59, 130, 246, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  python: {
    family: "python",
    shortTag: "PY",
    labelZh: "Python 科学计算脚本",
    accentColor: "#0284c7",
    tintColor: "rgba(2, 132, 199, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  jupyter: {
    family: "jupyter",
    shortTag: "NB",
    labelZh: "Jupyter 交互计算笔记本",
    accentColor: "#ea580c",
    tintColor: "rgba(234, 88, 12, 0.15)",
    isVisualThumb: true,
    isPaginated: true,
  },
  matlab: {
    family: "matlab",
    shortTag: "MAT",
    labelZh: "MATLAB 脚本与实时脚本",
    accentColor: "#d97706",
    tintColor: "rgba(217, 119, 6, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  cpp_cuda: {
    family: "cpp_cuda",
    shortTag: "C++",
    labelZh: "C / C++ / CUDA / Fortran 源码",
    accentColor: "#2563eb",
    tintColor: "rgba(37, 99, 235, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  web_ts_js: {
    family: "web_ts_js",
    shortTag: "TS",
    labelZh: "TypeScript / JS / Web 源码",
    accentColor: "#ca8a04",
    tintColor: "rgba(202, 138, 4, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  java_jvm: {
    family: "java_jvm",
    shortTag: "JVM",
    labelZh: "Java / JVM 源码与包",
    accentColor: "#dc2626",
    tintColor: "rgba(220, 38, 38, 0.14)",
    isVisualThumb: false,
    isPaginated: false,
  },
  imagej_macro: {
    family: "imagej_macro",
    shortTag: "IJM",
    labelZh: "ImageJ 宏脚本与伪彩表",
    accentColor: "#059669",
    tintColor: "rgba(5, 150, 105, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  shell_script: {
    family: "shell_script",
    shortTag: "SH",
    labelZh: "终端脚本与构建配置",
    accentColor: "#475569",
    tintColor: "rgba(71, 85, 105, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  config_structured: {
    family: "config_structured",
    shortTag: "CFG",
    labelZh: "结构化参数与配置文件",
    accentColor: "#7c3aed",
    tintColor: "rgba(124, 58, 237, 0.14)",
    isVisualThumb: false,
    isPaginated: false,
  },
  ml_checkpoint: {
    family: "ml_checkpoint",
    shortTag: "PT",
    labelZh: "机器学习模型与权重",
    accentColor: "#db2777",
    tintColor: "rgba(219, 39, 119, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  sqlite_db: {
    family: "sqlite_db",
    shortTag: "DB",
    labelZh: "本地数据库文件",
    accentColor: "#0369a1",
    tintColor: "rgba(3, 105, 161, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  image_raster_vector: {
    family: "image_raster_vector",
    shortTag: "IMG",
    labelZh: "科研图像与矢量插图",
    accentColor: "#0d9488",
    tintColor: "rgba(13, 148, 136, 0.15)",
    isVisualThumb: true,
    isPaginated: false,
  },
  video_media: {
    family: "video_media",
    shortTag: "VID",
    labelZh: "原位实验视频与媒体",
    accentColor: "#e11d48",
    tintColor: "rgba(225, 29, 72, 0.15)",
    isVisualThumb: true,
    isPaginated: false,
  },
  archive_bundle: {
    family: "archive_bundle",
    shortTag: "ZIP",
    labelZh: "压缩归档包",
    accentColor: "#b45309",
    tintColor: "rgba(180, 83, 9, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
  binary_exec: {
    family: "binary_exec",
    shortTag: "BIN",
    labelZh: "编译二进制与动态库",
    accentColor: "#52525b",
    tintColor: "rgba(82, 82, 91, 0.15)",
    isVisualThumb: false,
    isPaginated: false,
  },
};

/**
 * Stage 1: Authoritative standard extension lookup (checked FIRST so real
 * extensions like `In.pdf`, `Struers.pdf`, `data.json` NEVER collide with
 * Stage 2 scientific prefix patterns!).
 */
const STAGE1_STANDARD_EXT_MAP: Record<string, FileFormatFamily> = {
  // 1. PDF
  ".pdf": "pdf",
  // 2. Word / Rich document
  ".docx": "word",
  ".doc": "word",
  ".docm": "word",
  ".dotx": "word",
  ".rtf": "word",
  ".odt": "word",
  ".wps": "word",
  // 3. Excel / Workbooks
  ".xlsx": "excel",
  ".xls": "excel",
  ".xlsm": "excel",
  ".xlsb": "excel",
  ".ods": "excel",
  // 4. PowerPoint / Presentations
  ".pptx": "ppt",
  ".ppt": "ppt",
  ".pptm": "ppt",
  ".ppsx": "ppt",
  ".odp": "ppt",
  ".key": "ppt",
  // 5. Markdown / Notes
  ".md": "markdown_note",
  ".markdown": "markdown_note",
  ".mdx": "markdown_note",
  ".rst": "markdown_note",
  ".adoc": "markdown_note",
  ".org": "markdown_note",
  // 6. LaTeX & Bibliography
  ".tex": "latex_bib",
  ".bib": "latex_bib",
  ".bst": "latex_bib",
  ".sty": "latex_bib",
  ".cls": "latex_bib",
  ".ris": "latex_bib",
  ".csl": "latex_bib",
  ".enw": "latex_bib",
  ".nbib": "latex_bib",
  ".aux": "latex_bib",
  ".bbl": "latex_bib",
  ".blg": "latex_bib",
  ".toc": "latex_bib",
  ".lof": "latex_bib",
  ".lot": "latex_bib",
  ".synctex": "latex_bib",
  // 7. Plain Text & Logs
  ".txt": "text_log",
  ".log": "text_log",
  ".out": "text_log",
  ".err": "text_log",
  ".nfo": "text_log",
  ".lst": "text_log",
  // 8. COMSOL Multiphysics
  ".mph": "comsol_mph",
  ".mphbin": "comsol_mph",
  ".mphtxt": "comsol_mph",
  ".mphphb": "comsol_mph",
  // 9. OriginLab
  ".opju": "origin_plot",
  ".opj": "origin_plot",
  ".oggu": "origin_plot",
  ".oggm": "origin_plot",
  ".ogwu": "origin_plot",
  ".ogg": "origin_plot",
  ".otp": "origin_plot",
  ".otpu": "origin_plot",
  ".otw": "origin_plot",
  ".otwu": "origin_plot",
  // 10. Microscopy (TEM / STEM / SEM / EBSD)
  ".emd": "microscopy_emd_ebsd",
  ".h5oina": "microscopy_emd_ebsd",
  ".dm3": "microscopy_emd_ebsd",
  ".dm4": "microscopy_emd_ebsd",
  ".dm5": "microscopy_emd_ebsd",
  ".ser": "microscopy_emd_ebsd",
  ".emi": "microscopy_emd_ebsd",
  ".seq": "microscopy_emd_ebsd",
  ".osc": "microscopy_emd_ebsd",
  ".ang": "microscopy_emd_ebsd",
  ".ctf": "microscopy_emd_ebsd",
  ".crc": "microscopy_emd_ebsd",
  ".cpr": "microscopy_emd_ebsd",
  ".ebsp": "microscopy_emd_ebsd",
  ".hdr": "microscopy_emd_ebsd",
  ".mrc": "microscopy_emd_ebsd",
  // 11. AZtec & EDS Spectroscopy
  ".oipx": "aztec_eds",
  ".oip": "aztec_eds",
  ".rpl": "aztec_eds",
  ".smh": "aztec_eds",
  ".cdt": "aztec_eds",
  ".msa": "aztec_eds",
  ".emsa": "aztec_eds",
  ".spc": "aztec_eds",
  ".spt": "aztec_eds",
  ".eds": "aztec_eds",
  ".bcf": "aztec_eds",
  ".spx": "aztec_eds",
  // 12. XRD & Diffraction
  ".xrdml": "xrd_diffraction",
  ".pcr": "xrd_diffraction",
  ".jip": "xrd_diffraction",
  ".raw": "xrd_diffraction",
  ".uxd": "xrd_diffraction",
  ".cpi": "xrd_diffraction",
  ".cry": "xrd_diffraction",
  ".sum": "xrd_diffraction",
  ".brml": "xrd_diffraction",
  ".ras": "xrd_diffraction",
  ".rasx": "xrd_diffraction",
  ".mdi": "xrd_diffraction",
  ".xye": "xrd_diffraction",
  // 13. Crystal & Atomic Structures
  ".cif": "crystal_structure",
  ".mcif": "crystal_structure",
  ".vasp": "crystal_structure",
  ".poscar": "crystal_structure",
  ".contcar": "crystal_structure",
  ".stru": "crystal_structure",
  ".xyz": "crystal_structure",
  ".extxyz": "crystal_structure",
  ".pdb": "crystal_structure",
  ".pdbqt": "crystal_structure",
  ".sdf": "crystal_structure",
  ".mol": "crystal_structure",
  ".mol2": "crystal_structure",
  ".gro": "crystal_structure",
  ".xsf": "crystal_structure",
  ".vesta": "crystal_structure",
  ".cel": "crystal_structure",
  ".res": "crystal_structure",
  ".ins": "crystal_structure",
  // 14. Molecular Dynamics & Potentials
  ".lmp": "md_trajectory",
  ".lammpstrj": "md_trajectory",
  ".lammps": "md_trajectory",
  ".traj": "md_trajectory",
  ".dump": "md_trajectory",
  ".restart": "md_trajectory",
  ".meam": "md_trajectory",
  ".eam": "md_trajectory",
  ".alloy": "md_trajectory",
  ".fs": "md_trajectory",
  ".adp": "md_trajectory",
  ".tersoff": "md_trajectory",
  ".sw": "md_trajectory",
  ".airebo": "md_trajectory",
  ".reax": "md_trajectory",
  ".xtc": "md_trajectory",
  ".trr": "md_trajectory",
  ".dcd": "md_trajectory",
  // 15. DFT / First-Principles / CALPHAD
  ".kpt": "dft_quantum",
  ".orb": "dft_quantum",
  ".upf": "dft_quantum",
  ".psp": "dft_quantum",
  ".psp8": "dft_quantum",
  ".psf": "dft_quantum",
  ".wfc": "dft_quantum",
  ".mmn": "dft_quantum",
  ".amn": "dft_quantum",
  ".eig": "dft_quantum",
  ".win": "dft_quantum",
  ".chk": "dft_quantum",
  ".fchk": "dft_quantum",
  ".gjf": "dft_quantum",
  ".gau": "dft_quantum",
  ".com": "dft_quantum",
  ".tdb": "dft_quantum",
  ".pop": "dft_quantum",
  ".chg": "dft_quantum",
  ".dos": "dft_quantum",
  // 16. Tensor & Multidimensional Arrays
  ".npz": "tensor_array",
  ".npy": "tensor_array",
  ".mat": "tensor_array",
  ".h5": "tensor_array",
  ".hdf5": "tensor_array",
  ".hdf": "tensor_array",
  ".nc": "tensor_array",
  ".netcdf": "tensor_array",
  ".zarr": "tensor_array",
  ".parquet": "tensor_array",
  ".feather": "tensor_array",
  ".arrow": "tensor_array",
  ".fits": "tensor_array",
  // 17. Sampled Curves & Tabular Measurements
  ".csv": "curve_table",
  ".tsv": "curve_table",
  ".dat": "curve_table",
  ".xy": "curve_table",
  ".x_y": "curve_table",
  ".prn": "curve_table",
  ".jdx": "curve_table",
  ".dx": "curve_table",
  ".asc": "curve_table",
  ".tab": "curve_table",
  // 18. 3D CAD & Geometry Meshes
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
  ".ply": "cad_3d",
  ".gltf": "cad_3d",
  ".glb": "cad_3d",
  ".fbx": "cad_3d",
  ".3mf": "cad_3d",
  ".brep": "cad_3d",
  ".msh": "cad_3d",
  ".vtk": "cad_3d",
  ".vtu": "cad_3d",
  ".vtp": "cad_3d",
  ".xdmf": "cad_3d",
  // 19. Python
  ".py": "python",
  ".pyi": "python",
  ".pyw": "python",
  ".pyx": "python",
  ".pxd": "python",
  ".pyc": "python",
  ".pyo": "python",
  ".spec": "python",
  // 20. Jupyter Notebook
  ".ipynb": "jupyter",
  // 21. MATLAB / Simulink
  ".m": "matlab",
  ".mlx": "matlab",
  ".fig": "matlab",
  ".slx": "matlab",
  ".mdl": "matlab",
  ".mat_fig": "matlab",
  // 22. C / C++ / CUDA / Fortran / Rust / Go
  ".c": "cpp_cuda",
  ".cc": "cpp_cuda",
  ".cpp": "cpp_cuda",
  ".cxx": "cpp_cuda",
  ".h": "cpp_cuda",
  ".hh": "cpp_cuda",
  ".hpp": "cpp_cuda",
  ".hxx": "cpp_cuda",
  ".inl": "cpp_cuda",
  ".cu": "cpp_cuda",
  ".cuh": "cpp_cuda",
  ".ptx": "cpp_cuda",
  ".f": "cpp_cuda",
  ".for": "cpp_cuda",
  ".f77": "cpp_cuda",
  ".f90": "cpp_cuda",
  ".f95": "cpp_cuda",
  ".f03": "cpp_cuda",
  ".rs": "cpp_cuda",
  ".go": "cpp_cuda",
  ".cs": "cpp_cuda",
  // 23. Web / TypeScript / JavaScript
  ".ts": "web_ts_js",
  ".tsx": "web_ts_js",
  ".mts": "web_ts_js",
  ".cts": "web_ts_js",
  ".js": "web_ts_js",
  ".jsx": "web_ts_js",
  ".mjs": "web_ts_js",
  ".cjs": "web_ts_js",
  ".html": "web_ts_js",
  ".htm": "web_ts_js",
  ".css": "web_ts_js",
  ".scss": "web_ts_js",
  ".less": "web_ts_js",
  ".vue": "web_ts_js",
  ".svelte": "web_ts_js",
  // 24. Java & JVM
  ".java": "java_jvm",
  ".class": "java_jvm",
  ".jar": "java_jvm",
  ".jmod": "java_jvm",
  ".war": "java_jvm",
  ".groovy": "java_jvm",
  ".gradle": "java_jvm",
  ".clj": "java_jvm",
  ".kt": "java_jvm",
  ".kts": "java_jvm",
  ".scala": "java_jvm",
  // 25. ImageJ / Fiji Macro & LUT
  ".ijm": "imagej_macro",
  ".bsh": "imagej_macro",
  ".lut": "imagej_macro",
  ".roi": "imagej_macro",
  // 26. Shell / Batch / HPC Job / Build Scripts
  ".sh": "shell_script",
  ".bash": "shell_script",
  ".zsh": "shell_script",
  ".fish": "shell_script",
  ".ps1": "shell_script",
  ".psm1": "shell_script",
  ".psd1": "shell_script",
  ".bat": "shell_script",
  ".cmd": "shell_script",
  ".sbatch": "shell_script",
  ".slurm": "shell_script",
  ".pbs": "shell_script",
  ".lsf": "shell_script",
  ".cmake": "shell_script",
  ".mk": "shell_script",
  ".mak": "shell_script",
  ".ninja": "shell_script",
  // 27. Structured Config / Metadata
  ".json": "config_structured",
  ".jsonl": "config_structured",
  ".ndjson": "config_structured",
  ".json5": "config_structured",
  ".yaml": "config_structured",
  ".yml": "config_structured",
  ".toml": "config_structured",
  ".ini": "config_structured",
  ".cfg": "config_structured",
  ".conf": "config_structured",
  ".config": "config_structured",
  ".xml": "config_structured",
  ".rels": "config_structured",
  ".xsd": "config_structured",
  ".xsl": "config_structured",
  ".plist": "config_structured",
  ".properties": "config_structured",
  ".env": "config_structured",
  ".lock": "config_structured",
  // 28. ML / Deep Learning Checkpoints
  ".pth": "ml_checkpoint",
  ".pt": "ml_checkpoint",
  ".ckpt": "ml_checkpoint",
  ".safetensors": "ml_checkpoint",
  ".pb": "ml_checkpoint",
  ".pbtxt": "ml_checkpoint",
  ".pkl": "ml_checkpoint",
  ".pickle": "ml_checkpoint",
  ".joblib": "ml_checkpoint",
  ".onnx": "ml_checkpoint",
  ".pdiparams": "ml_checkpoint",
  ".pdmodel": "ml_checkpoint",
  ".pdopt": "ml_checkpoint",
  ".tflite": "ml_checkpoint",
  ".gguf": "ml_checkpoint",
  ".bin_model": "ml_checkpoint",
  // 29. SQLite & Local Databases
  ".sqlite": "sqlite_db",
  ".sqlite3": "sqlite_db",
  ".db": "sqlite_db",
  ".db3": "sqlite_db",
  ".mdb": "sqlite_db",
  ".accdb": "sqlite_db",
  ".dbf": "sqlite_db",
  ".duckdb": "sqlite_db",
  // 30. Raster & Vector Images
  ".png": "image_raster_vector",
  ".tif": "image_raster_vector",
  ".tiff": "image_raster_vector",
  ".jpg": "image_raster_vector",
  ".jpeg": "image_raster_vector",
  ".jfif": "image_raster_vector",
  ".webp": "image_raster_vector",
  ".bmp": "image_raster_vector",
  ".gif": "image_raster_vector",
  ".svg": "image_raster_vector",
  ".emf": "image_raster_vector",
  ".wmf": "image_raster_vector",
  ".psd": "image_raster_vector",
  ".psb": "image_raster_vector",
  ".ico": "image_raster_vector",
  ".icns": "image_raster_vector",
  ".eps": "image_raster_vector",
  ".ai": "image_raster_vector",
  ".heic": "image_raster_vector",
  ".avif": "image_raster_vector",
  ".tga": "image_raster_vector",
  ".exr": "image_raster_vector",
  // 31. Video & Audio Media
  ".mp4": "video_media",
  ".avi": "video_media",
  ".mov": "video_media",
  ".mkv": "video_media",
  ".webm": "video_media",
  ".wmv": "video_media",
  ".flv": "video_media",
  ".m4v": "video_media",
  ".mpg": "video_media",
  ".mpeg": "video_media",
  ".mp3": "video_media",
  ".wav": "video_media",
  ".flac": "video_media",
  ".m4a": "video_media",
  // 32. Archives & Bundles
  ".zip": "archive_bundle",
  ".7z": "archive_bundle",
  ".rar": "archive_bundle",
  ".gz": "archive_bundle",
  ".tgz": "archive_bundle",
  ".bz2": "archive_bundle",
  ".tbz2": "archive_bundle",
  ".xz": "archive_bundle",
  ".txz": "archive_bundle",
  ".tar": "archive_bundle",
  ".zst": "archive_bundle",
  ".lz4": "archive_bundle",
  ".whl": "archive_bundle",
  ".cab": "archive_bundle",
  ".iso": "archive_bundle",
  // 32b. Compiled Binaries, Shared Libraries & Executables
  ".exe": "binary_exec",
  ".dll": "binary_exec",
  ".pyd": "binary_exec",
  ".so": "binary_exec",
  ".dylib": "binary_exec",
  ".lib": "binary_exec",
  ".a": "binary_exec",
  ".o": "binary_exec",
  ".pdb_sym": "binary_exec",
  ".sys": "binary_exec",
  ".msi": "binary_exec",
  ".bin": "binary_exec",
  ".wasm": "binary_exec",
};

const VISUAL_THUMB_EXT_OVERRIDES = new Set<string>([
  ".tif",
  ".tiff",
  ".png",
  ".jpg",
  ".jpeg",
  ".webp",
  ".bmp",
  ".svg",
  ".gif",
  ".psd",
  ".emf",
  ".wmf",
  ".emd",
  ".h5oina",
  ".dm3",
  ".dm4",
  ".pdf",
  ".pptx",
  ".ppt",
  ".xlsx",
  ".xls",
  ".ods",
  ".csv",
  ".tsv",
  ".dat",
  ".xy",
  ".x_y",
  ".prn",
  ".jdx",
  ".xrdml",
  ".jip",
  ".mph",
  ".opju",
  ".oggu",
  ".opj",
  ".oipx",
  ".ipynb",
  ".lut",
  ".mp4",
  ".avi",
]);

const PAGINATED_EXT_OVERRIDES = new Set<string>([
  ".pdf",
  ".pptx",
  ".ppt",
  ".odp",
  ".xlsx",
  ".xls",
  ".ods",
  ".tif",
  ".tiff",
  ".ipynb",
  ".opju",
  ".opj",
  ".oggu",
]);

function isKnownFormatFamily(val?: string | null): val is FileFormatFamily {
  if (!val) return false;
  return Object.prototype.hasOwnProperty.call(FORMAT_FAMILY_META, val);
}

function extractBaseName(name?: string | null, relPath?: string | null): string {
  const n = (name ?? "").trim();
  if (n) {
    const clean = n.replace(/\\/g, "/");
    const slash = clean.lastIndexOf("/");
    return slash >= 0 ? clean.slice(slash + 1) : clean;
  }
  const rp = (relPath ?? "").trim().replace(/\\/g, "/");
  if (!rp) return "";
  const slash = rp.lastIndexOf("/");
  return slash >= 0 ? rp.slice(slash + 1) : rp;
}

function extractTrailingExt(baseName: string, explicitExt?: string | null): string {
  const exp = (explicitExt ?? "").trim().toLowerCase();
  if (exp) {
    const withDot = exp.startsWith(".") ? exp : `.${exp}`;
    if (!withDot.slice(1).includes("/") && !withDot.slice(1).includes("\\")) {
      return withDot;
    }
  }
  // Dotfiles like `.gitignore` have dot at index 0 and no later dot -> treat as dotfile in Stage 2
  const lastDot = baseName.lastIndexOf(".");
  if (lastDot > 0 && lastDot < baseName.length - 1) {
    return baseName.slice(lastDot).toLowerCase();
  }
  return "";
}

/**
 * Resolves any file across the corpus into one of the 32+1 canonical scientific
 * & general format families with zero prefix/extension collisions.
 */
export function resolveFileFormat(
  name?: string | null,
  ext?: string | null,
  relPath?: string | null,
  backendFamily?: string | null
): ResolvedFileFormat {
  const baseName = extractBaseName(name, relPath);
  const lowerBase = baseName.toLowerCase();
  const lowerPath = `${relPath ?? ""}/${baseName}`.replace(/\\/g, "/").toLowerCase();
  const trailingExt = extractTrailingExt(baseName, ext);

  const finalize = (family: FileFormatFamily): ResolvedFileFormat => {
    const meta = FORMAT_FAMILY_META[family];
    const isVisual =
      (trailingExt && VISUAL_THUMB_EXT_OVERRIDES.has(trailingExt)) ||
      (family === "imagej_macro" && trailingExt === ".lut");
    const isPaginated =
      meta.isPaginated || Boolean(trailingExt && PAGINATED_EXT_OVERRIDES.has(trailingExt));

    // Refine shortTag for multi-extension families so users see exact crisp tags when helpful
    let shortTag = meta.shortTag;
    if (family === "image_raster_vector" && trailingExt) {
      if (trailingExt === ".tif" || trailingExt === ".tiff") shortTag = "TIFF";
      else if (trailingExt === ".svg") shortTag = "SVG";
      else if (trailingExt === ".png") shortTag = "PNG";
      else if (trailingExt === ".jpg" || trailingExt === ".jpeg") shortTag = "JPG";
      else if (trailingExt === ".emf" || trailingExt === ".wmf") shortTag = "EMF";
      else if (trailingExt === ".psd") shortTag = "PSD";
    } else if (family === "microscopy_emd_ebsd" && trailingExt) {
      if (trailingExt === ".h5oina") shortTag = "EBSD";
      else if (trailingExt === ".dm3" || trailingExt === ".dm4") shortTag = "DM4";
      else if (trailingExt === ".ang" || trailingExt === ".ctf") shortTag = "EBSD";
    } else if (family === "aztec_eds" && trailingExt === ".oipx") {
      shortTag = "OIPX";
    } else if (family === "cpp_cuda" && trailingExt) {
      if (trailingExt === ".cu" || trailingExt === ".cuh") shortTag = "CUDA";
      else if (trailingExt === ".c" || trailingExt === ".h") shortTag = "C";
      else if (trailingExt.startsWith(".f")) shortTag = "F90";
      else if (trailingExt === ".rs") shortTag = "RS";
    } else if (family === "web_ts_js" && trailingExt) {
      if (trailingExt === ".js" || trailingExt === ".mjs" || trailingExt === ".cjs") shortTag = "JS";
      else if (trailingExt === ".html" || trailingExt === ".htm") shortTag = "HTML";
      else if (trailingExt === ".css" || trailingExt === ".scss") shortTag = "CSS";
    } else if (family === "matlab" && trailingExt === ".mlx") {
      shortTag = "MLX";
    } else if (family === "tensor_array" && trailingExt) {
      if (trailingExt === ".mat") shortTag = "MAT";
      else if (trailingExt === ".h5" || trailingExt === ".hdf5") shortTag = "HDF5";
      else if (trailingExt === ".npy") shortTag = "NPY";
    } else if (family === "cad_3d" && trailingExt) {
      if (trailingExt === ".stl") shortTag = "STL";
      else if (trailingExt === ".step" || trailingExt === ".stp") shortTag = "STEP";
      else if (trailingExt === ".dwg" || trailingExt === ".dxf") shortTag = trailingExt.slice(1).toUpperCase();
    } else if (family === "ml_checkpoint" && trailingExt) {
      if (trailingExt === ".onnx") shortTag = "ONNX";
      else if (trailingExt === ".pkl" || trailingExt === ".pickle") shortTag = "PKL";
    }

    return {
      ...meta,
      shortTag,
      isVisualThumb: Boolean(isVisual || meta.family === "pdf" || meta.family === "ppt"),
      isPaginated,
      normalizedExt: trailingExt,
      isBinaryExec: family === "binary_exec",
    };
  };

  if (isKnownFormatFamily(backendFamily)) {
    return finalize(backendFamily);
  }

  // Special exact compound filenames checked before generic `.raw` / `.obj` / `.in`
  if (
    lowerBase === "type.raw" ||
    lowerBase === "type_map.raw" ||
    lowerBase.endsWith(".lammpstrj.gz")
  ) {
    return finalize("md_trajectory");
  }
  if (lowerBase === "cmakelists.txt") {
    return finalize("shell_script");
  }
  if (trailingExt === ".obj") {
    // Disambiguate C/C++ compiler object files vs Wavefront 3D meshes
    if (/(?:build|cmake|debug|release|x64|obj|msvc|gcc)\//.test(lowerPath)) {
      return finalize("binary_exec");
    }
    return finalize("cad_3d");
  }
  if (trailingExt === ".in") {
    if (/lammps/.test(lowerPath) || /^in\./.test(lowerBase)) {
      return finalize("md_trajectory");
    }
    return finalize("dft_quantum");
  }
  if (trailingExt === ".pth") {
    if (/site-packages|\.dist-info/.test(lowerPath)) {
      return finalize("python");
    }
    return finalize("ml_checkpoint");
  }

  // -------------------------------------------------------------------------
  // STAGE 1: Known Standard Extensions FIRST (Prevents `In.pdf` / `Struers.pdf` collisions!)
  // -------------------------------------------------------------------------
  if (trailingExt && Object.prototype.hasOwnProperty.call(STAGE1_STANDARD_EXT_MAP, trailingExt)) {
    return finalize(STAGE1_STANDARD_EXT_MAP[trailingExt]);
  }

  // Handle compound archive extensions like `.tar.gz`, `.tar.xz`, `.tar.bz2`
  if (/\.(?:tar\.(?:gz|xz|bz2|zst)|tgz|tbz2)$/i.test(lowerBase)) {
    return finalize("archive_bundle");
  }

  // -------------------------------------------------------------------------
  // STAGE 2: Scientific Prefix / Extensionless / Pseudo-Extension Families
  // -------------------------------------------------------------------------
  // 13. Crystal structures (`POSCAR*`, `CONTCAR*`, ABACUS `STRU*`)
  if (/^(?:poscar|contcar)(?:[_.-].*)?$/i.test(baseName)) {
    return finalize("crystal_structure");
  }
  if (/^stru(?:[_.-][a-z0-9_-]+)?$/i.test(baseName)) {
    return finalize("crystal_structure");
  }

  // 14. Molecular dynamics (`XDATCAR*`, `MOVEMENT*`, LAMMPS `in.*`, `data.*`, `log.lammps*`, DeePMD sets)
  if (/^(?:xdatcar|movement)(?:[_.-].*)?$/i.test(baseName)) {
    return finalize("md_trajectory");
  }
  if (
    /^in\.[a-z0-9_.-]+$/i.test(baseName) ||
    /^data\.[a-z0-9_.-]+$/i.test(baseName) ||
    /^log\.lammps(?:[_.-].*)?$/i.test(baseName) ||
    /^log\.[a-z0-9_.-]+$/i.test(baseName)
  ) {
    return finalize("md_trajectory");
  }
  if (
    /^(?:coord|box|force|energy|virial)(?:\.raw|\.npy)?$/i.test(baseName) &&
    /(?:deepmd|dp|set\.\d+|train|md|lammps)/i.test(lowerPath)
  ) {
    return finalize("md_trajectory");
  }

  // 15. DFT & Quantum (`INCAR*`, `KPOINTS*`, `OUTCAR*`, `OSZICAR*`, `CHGCAR*`, `CHG*`, `WAVECAR*`, `POTCAR*`, `DOSCAR*`, `EIGENVAL*`, `PROCAR*`, `LOCPOT*`, `ELFCAR*`, `IBZKPT*`, `PCDAT*`, `REPORT*`, ABACUS `INPUT*`, `KPT*`)
  if (
    /^(?:incar|kpoints|outcar|oszicar|chgcar|chg|wavecar|potcar|doscar|eigenval|procar|locpot|elfcar|ibzkpt|pcdat|vasprun)(?:[_.-].*)?$/i.test(
      baseName
    )
  ) {
    return finalize("dft_quantum");
  }
  if (/^(?:input|kpt)(?:[_.-][a-z0-9_-]+)?$/i.test(baseName)) {
    return finalize("dft_quantum");
  }

  // 26. Build & Shell Extensionless (`Makefile*`, `GNUmakefile`, `Dockerfile*`, ` Vagrantfile`, `Justfile`)
  if (/^(?:makefile|gnumakefile|dockerfile|containerfile|justfile|vagrantfile|procfile)(?:[_.-].*)?$/i.test(baseName)) {
    return finalize("shell_script");
  }

  // 5. Markdown / Repo Notes (`README*`, `CHANGELOG*`, `AUTHORS*`, `CONTRIBUTING*`, `TODO*`)
  if (/^(?:readme|changelog|changes|history|authors|contributors|contributing|todo|roadmap)(?:[_.-].*)?$/i.test(baseName)) {
    return finalize("markdown_note");
  }

  // 7. License / Legal / Plain Notices (`LICENSE*`, `LICENCE*`, `COPYING*`, `NOTICE*`, `PATENTS*`)
  if (/^(?:license|licence|copying|notice|patents|version)(?:[_.-].*)?$/i.test(baseName)) {
    return finalize("text_log");
  }

  // 19. Python Packaging Metadata (`RECORD`, `METADATA`, `WHEEL`, `INSTALLER`, `REQUESTED`, `PKG-INFO`, `Pipfile`)
  if (
    /^(?:record|metadata|wheel|installer|requested|pkg-info|pipfile|entry_points)$/i.test(
      baseName
    )
  ) {
    return finalize("python");
  }

  // 27. Dotfiles (`.gitignore`, `.gitattributes`, `.gitmodules`, `.clang-format`, `.flake8`, `.editorconfig`, `.dockerignore`, `.npmignore`, `.python-version`, `.bashrc`, `.zshrc`)
  if (baseName.startsWith(".") && baseName.length > 1) {
    if (/^\.(?:bashrc|bash_profile|zshrc|zprofile|profile)$/i.test(baseName)) {
      return finalize("shell_script");
    }
    return finalize("config_structured");
  }

  // Numeric step/frame suffixes on trajectory dumps (e.g. `dump.10000`, `restart.50000`)
  if (/^(?:dump|restart)\.\d+$/i.test(baseName)) {
    return finalize("md_trajectory");
  }

  // Default fallback: if has unknown extension or binary, use text_log for readable-sounding names or binary_exec
  if (!trailingExt) {
    return finalize("text_log");
  }
  return finalize("binary_exec");
}
