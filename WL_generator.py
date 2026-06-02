# -*- coding: utf-8 -*-
"""
WL_generator.py — генерация Worklist для ELISA и DeepWell планшетов по TPL/summary/scan.

Ключевая логика:
1) На каждом запуске обрабатывается партия до 3 планшетов одного типа.
2) Сначала ТОЛЬКО ELISA (НЕ DWP), партиями до 3, с удалением обработанных строк из summary.
3) Когда ELISA заканчиваются — показывается предупреждение и обрабатываются ТОЛЬКО DWP, также партиями до 3.
4) Никогда не смешиваем типы в одном окне и не удаляем строки обоих типов в один запуск.

Тип планшета определяется по purpose_dict:
- Если предпоследнее поле purpose_dict[purpose_key] > 300 — DeepWell.
- Иначе — ELISA.

Ожидаемые переменные в Driver_config.py:
- HOST, PORT, purpose_dict, TPLdir, logdir, outputdir, summary_dir, wl_dir
- (опционально) переопределяемые константы и параметры R_* и индексы SCAN_* и т.п.

Доп. флаги (опционально):
- FLAGS_PATH — путь к FLAGS.txt. Если не задан, используем summary_dir/FLAGS.txt, иначе ./FLAGS.txt

Добавленные фичи:
- Если показано окно-предупреждение о переходе к DWP — записать "1" в 3-ю строку FLAGS.txt, иначе "0".
- Если plates_summary содержит только заголовок (нет описаний планшетов) — показать окно "Все планшеты раскапаны."
  и записать "1" во 2-ю строку FLAGS.txt, иначе "0".
- Сохранять копии всех сформированных рабочих листов (WL_ELISA.gwl, WL_DWP.gwl) в последнюю папку внутри logdir
  с именем вида log_*; если такой нет — создать новую папку log_{YYYYMMDD_HHMMSS}. Имя копии содержит метку даты/времени.

Изменения по требованиям:
- Строки разведения (R-строки) НЕ попадают в WL_ELISA.gwl и WL_DWP.gwl; они сохраняются отдельно:
  - WL_diluent_ELISA.gwl — для ELISA партий
  - WL_diluent_DWP.gwl   — для DWP партий
- Файлы WL_diluent_* также копируются в последнюю папку log_*.
- Если в текущем запуске сформированы R-строки, в первую строку FLAGS.txt записывается "1"
  (в начале запуска первая строка сбрасывается в "0").
- Поддерживаются раздельные классы жидкости для R-строк:
  - R_LIQUID_CLASS_ELISA
  - R_LIQUID_CLASS_DWP
  Оба берутся из Driver_config с fallback к старому R_LIQUID_CLASS и безопасными дефолтами.

Доп. изменение по просьбе пользователя:
- Порядок формирования A/D-строк изменён: на одну A-строку приходится ровно одна D-строка.
  Т.е. вместо одной аспирации на суммарный объём и нескольких D — выполняется цикл A(vol) → D(vol) для каждого назначения.
"""

import os
import csv
import glob
import shutil
from pprint import pprint
from collections import defaultdict

import sys
from pathlib import Path
from datetime import datetime

# Временное добавление Desktop для импорта Driver_config из пользовательской среды
desktop = Path.home() / "Desktop"
sys.path.insert(0, str(desktop))

# =========================
# Загрузка конфигурации
# =========================
try:
    import importlib
    cfg = importlib.import_module('Driver_config')

    # Базовые параметры
    HOST         = getattr(cfg, 'HOST', None)
    PORT         = getattr(cfg, 'PORT', None)
    purpose_dict = getattr(cfg, 'purpose_dict', {})
    TPLdir       = getattr(cfg, 'TPLdir', "")
    logdir       = getattr(cfg, 'logdir', "")
    outputdir    = getattr(cfg, 'outputdir', "")
    summary_dir  = getattr(cfg, 'summary_dir', "")
    wl_dir       = getattr(cfg, 'wl_dir', "")

    # Параметры R (из конфига с дефолтами)
    R_DITI_REUSE_ELISA = getattr(cfg, 'R_DITI_REUSE_ELISA', 10)
    R_MULTI_MAX_ELISA  = getattr(cfg, 'R_MULTI_MAX_ELISA', 10)
    R_DIRECTION_ELISA  = getattr(cfg, 'R_DIRECTION_ELISA', 0)

    R_DITI_REUSE_DWP = getattr(cfg, 'R_DITI_REUSE_DWP', 36)
    R_MULTI_MAX_DWP  = getattr(cfg, 'R_MULTI_MAX_DWP', 1)
    R_DIRECTION_DWP  = getattr(cfg, 'R_DIRECTION_DWP', 0)

    # Раздельные классы жидкости для R (с обратной совместимостью)
    R_LIQUID_CLASS_ELISA = getattr(cfg, 'R_LIQUID_CLASS_ELISA',
                            getattr(cfg, 'R_LIQUID_CLASS', 'Water free dispense'))
    R_LIQUID_CLASS_DWP   = getattr(cfg, 'R_LIQUID_CLASS_DWP', R_LIQUID_CLASS_ELISA)

    # Доп. путь к FLAGS.txt (опционально)
    FLAGS_PATH = getattr(cfg, 'FLAGS_PATH', None)

except Exception as e:
    print('Не удалось загрузить конфиг:', e)
    # Дефолты при отсутствии Driver_config
    purpose_dict = {}
    TPLdir = ""
    logdir = ""
    outputdir = ""
    summary_dir = ""
    wl_dir = ""
    R_DITI_REUSE_ELISA = 10
    R_MULTI_MAX_ELISA  = 10
    R_DIRECTION_ELISA  = 0
    R_DITI_REUSE_DWP   = 36
    R_MULTI_MAX_DWP    = 1
    R_DIRECTION_DWP    = 0
    FLAGS_PATH         = None
    R_LIQUID_CLASS_ELISA = 'Water free dispense'
    R_LIQUID_CLASS_DWP   = R_LIQUID_CLASS_ELISA

# =========================
# Константы (могут быть переопределены в Driver_config)
# =========================

# Метки планшетов (RackLabel) — порядок размещения на столе
DEFAULT_PLATE_LABELS = ["D1", "D2", "D3"]

# Индексы полей scan.csv
SCAN_RACK_LABEL_IDX = globals().get('SCAN_RACK_LABEL_IDX', 4)
SCAN_POSITION_IDX   = globals().get('SCAN_POSITION_IDX',   2)
SCAN_RACK_TYPE_IDX  = globals().get('SCAN_RACK_TYPE_IDX',  3)

# Маска файла списка планшетов
PLATES_SUMMARY_MASK = globals().get('PLATES_SUMMARY_MASK', 'plates_summary_*..csv') if False else 'plates_summary_*.csv'

# RackType для аспирации
ASPIRATE_RACKTYPE = "Tube 13*100mm 16 Pos"

# RackType'ы для диспенса
D_RACKTYPE_DEEPWELL = "96 Well DeepWell square"
D_RACKTYPE_ELISA    = "96 Well ELISA Strips"

# Русские названия типов планшетов для GUI
RU_PLATE_NAME_ELISA = "ИФА-планшет"
RU_PLATE_NAME_DWP   = "Глубоколуночный планшет"

# Параметры R-работы по умолчанию (диапазоны желобов)
R_TROUGH_FIRST = globals().get('R_TROUGH_FIRST', 1)
R_TROUGH_LAST  = globals().get('R_TROUGH_LAST',  8)

# Имёна выходных WL-файлов
WL_ELISA_FILENAME         = "WL_ELISA.gwl"
WL_DWP_FILENAME           = "WL_DWP.gwl"
WL_DILUENT_FILENAME_ELISA = "WL_diluent_ELISA.gwl"
WL_DILUENT_FILENAME_DWP   = "WL_diluent_DWP.gwl"

# =========================
# Утилиты
# =========================

def timestamp_str():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def find_latest_by_mask(directory: str, mask: str):
    if not directory or not os.path.isdir(directory):
        return None
    pattern = os.path.join(directory, mask)
    files = glob.glob(pattern)
    if not files:
        return None
    files.sort(key=os.path.getmtime, reverse=True)
    return files[0]


def read_scan_csv(csv_path: str, delimiter=';', skip_header=True,
                  rack_label_idx=SCAN_RACK_LABEL_IDX,
                  position_idx=SCAN_POSITION_IDX,
                  rack_type_idx=SCAN_RACK_TYPE_IDX):
    """
    Читает scan.csv (штрихкод в последнем столбце).
    Возвращает dict: barcode -> [RackLabel, Position, RackType]
    """
    data = {}
    with open(csv_path, 'r', encoding='utf-8-sig', newline='') as f:
        reader = csv.reader(f, delimiter=delimiter, skipinitialspace=True)
        if skip_header:
            next(reader, None)
        for row in reader:
            if not row:
                continue
            barcode = row[-1].strip() if row[-1] is not None else ""
            if not barcode:
                continue

            def safe(idx):
                return row[idx].strip() if (0 <= idx < len(row) and row[idx] is not None) else ""

            rack_label = safe(rack_label_idx)
            position   = safe(position_idx)
            rack_type  = safe(rack_type_idx)
            data[barcode] = [rack_label, position, rack_type]
    return data


def read_latest_plates_summary(directory: str, mask=PLATES_SUMMARY_MASK):
    """
    Читает последний plates_summary_*.csv.
    Возвращает:
      items: [(plate_name_no_ext, purpose_key), ...]
      path: полный путь к summary-файлу
    """
    path = find_latest_by_mask(directory, mask)
    if not path:
        raise FileNotFoundError(f"Не найден plates_summary по маске {mask} в {directory}")

    items = []
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        reader = csv.reader(f, delimiter=';', skipinitialspace=True)
        for row in reader:
            if not row or len(row) < 2:
                continue
            c1 = (row[0] or "").strip()
            c2 = (row[1] or "").strip()
            if not c1 or not c2:
                continue
            if c1.upper().startswith('PLATE') or c2.upper().startswith('PURPOSE'):
                continue
            plate_name = c1
            purpose_key = c2
            # удалим расширение если дали
            if plate_name.lower().endswith(('.csv', '.tpl', '.TPL')):
                plate_name = plate_name.rsplit('.', 1)[0]
            items.append((plate_name, purpose_key))

    if not items:
        raise RuntimeError(f"Пустой или некорректный список планшетов в {os.path.basename(path)}")
    return items, path

# =========================
# Парсинг TPL (A1..H12)
# =========================

ROW_INDEX = {r: i for i, r in enumerate(list("ABCDEFGH"), start=1)}

def well_to_position_landscape(well: str) -> int:
    """
    'D1' -> 4, 'A2' -> 9 ... (Tecan landscape)
    """
    w = (well or "").strip().upper()
    if len(w) < 2:
        raise ValueError(f"Некорректная лунка: '{well}'")
    row = w[0]
    try:
        col = int(w[1:])
    except Exception:
        raise ValueError(f"Некорректная лунка: '{well}'")
    if row not in ROW_INDEX or col < 1:
        raise ValueError(f"Некорректная лунка: '{well}'")
    return (col - 1) * 8 + ROW_INDEX[row]


def read_tpl_well_assignments(tpl_path: str):
    """
    Читает TPL-файл:
      H;...    — заголовок
      D;0;{barcode};{WellName};1.000;
    Возвращает список (barcode, well_name).
    """
    rows = []
    with open(tpl_path, 'r', encoding='utf-8-sig') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('H;'):
                continue
            parts = line.split(';')
            if parts and parts[0] == 'D' and len(parts) >= 5:
                barcode = (parts[2] or "").strip()
                well_name = (parts[3] or "").strip()
                if barcode and well_name:
                    rows.append((barcode, well_name))
    return rows

# =========================
# purpose_dict helpers
# =========================

def get_volume_for_purpose(purpose_key: str) -> float:
    """
    Объём образца (A/D) берём из purpose_dict[purpose_key][2]
    """
    pd = globals().get('purpose_dict', {})
    if purpose_key not in pd:
        raise RuntimeError(f"purpose_key '{purpose_key}' отсутствует в purpose_dict")
    raw_vol = str(pd[purpose_key][2]).strip()
    if not raw_vol:
        raise RuntimeError(f"В purpose_dict для '{purpose_key}' не задан объём (index 2)")
    return float(raw_vol.replace(',', '.'))


def get_dispense_racktype_for_purpose(purpose_key: str) -> str:
    """
    Если предпоследний элемент purpose_dict[purpose_key] > 300 => DeepWell, иначе ELISA.
    Пустые/нечисловые — 0.
    """
    pd = globals().get('purpose_dict', {})
    if purpose_key not in pd:
        raise RuntimeError(f"purpose_key '{purpose_key}' отсутствует в purpose_dict")

    val = 0
    try:
        raw = str(pd[purpose_key][-2]).strip()
        if raw:
            val = int(float(raw.replace(',', '.')))
    except Exception:
        val = 0
    return D_RACKTYPE_DEEPWELL if val > 300 else D_RACKTYPE_ELISA


def get_diluent_spec_for_purpose(purpose_key: str):
    """
    Для R-строк:
      предпоследний элемент -> объём разведения (float),
      последний элемент     -> RackLabel источника (trough).
    Возвращает (source_label, dil_vol) или None.
    """
    pd = globals().get('purpose_dict', {})
    if purpose_key not in pd:
        return None

    raw_vol = str(pd[purpose_key][-2]).strip() if len(pd[purpose_key]) >= 2 else ""
    if not raw_vol:
        return None

    try:
        dil_vol = float(raw_vol.replace(',', '.'))
    except Exception:
        return None

    source_label = str(pd[purpose_key][-1]).strip() if len(pd[purpose_key]) >= 1 else ""
    if not source_label:
        return None

    return source_label, dil_vol


def get_russian_test_name(purpose_key: str) -> str:
    pd = globals().get('purpose_dict', {})
    if purpose_key in pd and len(pd[purpose_key]) >= 1:
        return str(pd[purpose_key][0]).strip()
    return purpose_key

# =========================
# Поиск TPL по имени из summary
# =========================

def resolve_tpl_path(tpl_dir: str, plate_name: str) -> str:
    """
    Ищем: plate_name, plate_name.csv, plate_name.tpl, plate_name.TPL
    """
    candidates = [
        os.path.join(tpl_dir, plate_name),
        os.path.join(tpl_dir, plate_name + ".csv"),
        os.path.join(tpl_dir, plate_name + ".tpl"),
        os.path.join(tpl_dir, plate_name + ".TPL"),
    ]
    path = next((p for p in candidates if os.path.isfile(p)), None)
    if not path:
        raise FileNotFoundError(f"Не найден TPL-файл для '{plate_name}' (пробовал: {', '.join(candidates)})")
    return path

# =========================
# GUI
# =========================

def show_ui_assignment(mapping_items, deepwell_notice=False):
    """
    Показывает окно со списком выбранных TPL и их назначений.
    Если deepwell_notice=True, предварительно покажет предупреждение:
      «Внимание! Продолжение работы с глубоколуночными планшетами.»

    Возвращает:
      shown_warning: bool — было ли показано предупреждение о DWP.
    """
    shown_warning = False
    try:
        import tkinter as tk
        from tkinter import ttk, messagebox
    except Exception as e:
        print(f"[GUI FALLBACK] Не удалось инициализировать Tkinter: {e}")
        return shown_warning

    if deepwell_notice:
        root0 = tk.Tk()
        root0.withdraw()
        try:
            messagebox.showwarning(
                "Внимание!",
                "Продолжение работы с глубоколуночными планшетами."
            )
            shown_warning = True
        finally:
            root0.destroy()

    root = tk.Tk()
    root.title("Разместите планшеты на рабочем столе")

    width = 820
    height_per = 90
    padding = 12
    total_height = padding*2 + (height_per * max(1, len(mapping_items))) + 60

    canvas = tk.Canvas(root, width=width, height=total_height)
    canvas.pack(fill="both", expand=True)

    x0 = padding
    x1 = width - padding
    y = padding

    for plate_label, basename, test_name_ru, plate_kind_ru in mapping_items:
        y0 = y
        y1 = y + height_per - 10
        canvas.create_rectangle(x0, y0, x1, y1, outline="#444", width=2, fill="#f7f7f9")
        left_text = f"{plate_label}"
        right_text = f"{basename}  |  тест: {test_name_ru}  |  тип: {plate_kind_ru}"
        canvas.create_text(x0 + 12, (y0 + y1)//2, anchor="w", text=str(left_text), font=("Segoe UI Semibold", 12))
        canvas.create_text(x1 - 12, (y0 + y1)//2, anchor="e", text=str(right_text), font=("Segoe UI", 11))
        y += height_per

    try:
        from tkinter import ttk  # already imported above in try, but safe
        btn = ttk.Button(root, text="Продолжить", command=root.destroy)
        btn.place(x=width//2 - 30, y=total_height - 50, width=85, height=30)
    except Exception:
        pass

    root.resizable(False, False)
    root.mainloop()

    return shown_warning

# =========================
# R-настройки по типу
# =========================

def get_r_params(mode: str):
    """
    mode: "ELISA" | "DWP"
    Возвращает (diti_reuse, multi_max, direction)
    """
    m = (mode or "").upper()
    if m == "DWP":
        return (R_DITI_REUSE_DWP, R_MULTI_MAX_DWP, R_DIRECTION_DWP)
    return (R_DITI_REUSE_ELISA, R_MULTI_MAX_ELISA, R_DIRECTION_ELISA)

# =========================
# Разделение по ФАКТИЧЕСКОМУ типу из purpose_dict
# =========================

def split_by_plate_kind(summary_items):
    """
    Делит список на два по фактическому типу из purpose_dict:
      - non_dwp: те, для кого get_dispense_racktype_for_purpose(...) == ELISA
      - dwp:     те, для кого ... == DEEPWELL
    """
    non_dwp, dwp = [], []
    for plate_name, purpose_key in (summary_items or []):
        try:
            rt = get_dispense_racktype_for_purpose(purpose_key)
        except Exception:
            # Если ключа нет в purpose_dict — считаем ELISA по умолчанию
            rt = D_RACKTYPE_ELISA
        if rt == D_RACKTYPE_DEEPWELL:
            dwp.append((plate_name, purpose_key))
        else:
            non_dwp.append((plate_name, purpose_key))
    return non_dwp, dwp

# =========================
# Генерация WL (A/D/W) + сбор для R
# =========================

def build_worklist_for_items(tpl_dir, items, scan_data, plate_labels=None, force_deepwell=False, show_gui=True):
    """
    На вход:
      items: список (plate_name, purpose_key)
    Возвращает:
      lines: WL строки (A/D/W),
      processed_tpl_basenames: имена TPL (basename),
      plate_purpose_to_positions: dict[(plate_label, purpose_key)] -> sorted list of dst positions
      plate_purpose_to_racktype: dict[(plate_label, purpose_key)] -> racktype (для R)
      dwp_warning_shown: bool — было ли показано DWP-предупреждение
    """
    if not items:
        return [], [], {}, {}, False

    plate_labels = plate_labels or globals().get('PLATE_LABELS', None) or DEFAULT_PLATE_LABELS
    if len(items) > len(plate_labels):
        items = items[:len(plate_labels)]

    tpl_map = []
    for i, (plate_name, pkey) in enumerate(items):
        vol = get_volume_for_purpose(pkey)
        d_rt = D_RACKTYPE_DEEPWELL if force_deepwell else get_dispense_racktype_for_purpose(pkey)
        plate_label = plate_labels[i]
        tpl_path = resolve_tpl_path(tpl_dir, plate_name)
        tpl_map.append((tpl_path, plate_label, pkey, vol, d_rt))

    # GUI: показываем имена тестов и тип планшета; предупреждение только для DWP при необходимости
    dwp_warning_shown = False
    if show_gui:
        try:
            mapping_items = []
            for (p, pl, pk, _, d_rt) in tpl_map:
                test_name_ru = get_russian_test_name(pk)
                plate_kind_ru = RU_PLATE_NAME_DWP if d_rt == D_RACKTYPE_DEEPWELL else RU_PLATE_NAME_ELISA
                mapping_items.append((pl, os.path.basename(p), test_name_ru, plate_kind_ru))
            dwp_warning_shown = show_ui_assignment(mapping_items, deepwell_notice=force_deepwell)
        except Exception as e:
            print(f"[GUI FALLBACK] Не удалось показать назначение TPL/тестов ({e})")

    # Сбор назначений
    barcode_to_dests = defaultdict(list)
    plate_purpose_to_positions = defaultdict(list)
    plate_purpose_to_racktype = {}

    for path, plate_label, pkey, vol, d_rt in tpl_map:
        rows = read_tpl_well_assignments(path)
        for barcode, well in rows:
            dst_pos = well_to_position_landscape(well)
            barcode_to_dests[barcode].append((plate_label, dst_pos, vol, d_rt))
            plate_purpose_to_positions[(plate_label, pkey)].append(dst_pos)
            plate_purpose_to_racktype[(plate_label, pkey)] = d_rt

    # Формирование WL (A/D/W): 1 A -> 1 D
    lines = []
    for barcode, dests in barcode_to_dests.items():
        src_label, src_pos, _ = scan_data.get(barcode, ["S1", "1", ""])
        for plate_label, dst_pos, vol, d_rt in dests:
            vol_str = format(vol, '.3f').rstrip('0').rstrip('.')
            lines.append(f"A;{src_label};;{ASPIRATE_RACKTYPE};{src_pos};;{vol_str}")
            lines.append(f"D;{plate_label};;{d_rt};{dst_pos};;{vol_str}")
        lines.append("W;")

    processed_tpl_basenames = [os.path.basename(p) for (p, _, __, ___, ____) in tpl_map]
    for key in list(plate_purpose_to_positions.keys()):
        plate_purpose_to_positions[key] = sorted(set(plate_purpose_to_positions[key]))

    return lines, processed_tpl_basenames, plate_purpose_to_positions, plate_purpose_to_racktype, dwp_warning_shown

# =========================
# Генерация R-строк
# =========================

def build_diluent_worklist_lines(plate_purpose_to_positions, plate_purpose_to_racktype, r_params):
    """
    Создаёт R-строки для пар (plate_label, purpose_key), если в purpose_dict задан объём разведения.
    r_params: (diti_reuse, multi_max, direction)
    """
    diti_reuse, multi_max, direction = r_params
    lines = []
    if not plate_purpose_to_positions:
        return lines

    pd = globals().get('purpose_dict', {})

    for (plate_label, purpose_key), positions in plate_purpose_to_positions.items():
        if purpose_key not in pd or not positions:
            continue

        spec = get_diluent_spec_for_purpose(purpose_key)
        if not spec:
            continue

        source_label, diluent_volume = spec
        first_pos = min(positions)
        last_pos  = max(positions)

        d_racktype = plate_purpose_to_racktype.get((plate_label, purpose_key), D_RACKTYPE_ELISA)
        dst_racktype_for_R = D_RACKTYPE_ELISA if d_racktype == D_RACKTYPE_ELISA else D_RACKTYPE_DEEPWELL

        # Выбор класса жидкости в зависимости от назначения (ELISA/DWP)
        liquid_class = R_LIQUID_CLASS_ELISA if dst_racktype_for_R == D_RACKTYPE_ELISA else R_LIQUID_CLASS_DWP

        line1 = (
            f"R;{source_label};;Trough 100ml;{R_TROUGH_FIRST};{R_TROUGH_LAST};"
            f"{plate_label};;{dst_racktype_for_R};"
            f"{first_pos};{last_pos};{format(diluent_volume, '.3f').rstrip('0').rstrip('.')};{liquid_class};"
        )
        line2 = f"{diti_reuse};{multi_max};{direction}"

        lines.append(line1 + line2 + '\nW;')

    return lines

# =========================
# Сохранение WL
# =========================

def save_worklist(lines, wl_dir_path, filename):
    """
    Сохраняет WL-строки в файл filename внутри wl_dir_path.
    """
    if not wl_dir_path:
        raise ValueError("wl_dir не задан.")
    if os.path.isfile(wl_dir_path):
        wl_dir_path = os.path.dirname(wl_dir_path)
    os.makedirs(wl_dir_path, exist_ok=True)
    out_path = os.path.join(wl_dir_path, filename)
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    return out_path

# =========================
# Копирование WL в последнюю папку log_* внутри logdir
# =========================

def _ensure_logdir_root(path: str) -> bool:
    """
    Убедиться, что корневой каталог logdir существует.
    """
    if not path:
        return False
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except Exception as e:
        print(f"[LOG COPY] Не удалось создать logdir '{path}': {e}")
        return False


def _find_or_create_latest_log_subdir(root: str) -> str:
    """
    Найти последнюю по времени модификации папку внутри root,
    имя которой начинается с 'log_'. Если такой нет — создать новую
    log_{YYYYMMDD_HHMMSS} и вернуть её путь.
    """
    if not root or not os.path.isdir(root):
        return None

    candidates = []
    try:
        for entry in os.scandir(root):
            if entry.is_dir() and entry.name.startswith("log_"):
                candidates.append(entry.path)
    except Exception as e:
        print(f"[LOG COPY] Ошибка сканирования '{root}': {e}")

    if candidates:
        # сортируем по mtime по убыванию
        candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return candidates[0]

    # если нет папок log_*, создадим
    new_name = f"log_{timestamp_str()}"
    new_path = os.path.join(root, new_name)
    try:
        os.makedirs(new_path, exist_ok=True)
        return new_path
    except Exception as e:
        print(f"[LOG COPY] Не удалось создать '{new_path}': {e}")
        return None


def _copy_wl_to_latest_logdir(src_path: str, logdir_root: str):
    """
    Копирует файл рабочего листа src_path в последнюю папку log_* внутри logdir_root.
    Имя копии дополняется меткой времени: базовое_имя_{YYYYMMDD_HHMMSS}.расширение
    """
    if not src_path or not os.path.isfile(src_path):
        print(f"[LOG COPY] Исходный WL не найден: {src_path}")
        return

    if not _ensure_logdir_root(logdir_root):
        return

    target_dir = _find_or_create_latest_log_subdir(logdir_root)
    if not target_dir:
        print(f"[LOG COPY] Не удалось определить папку для копии внутри '{logdir_root}'")
        return

    base = os.path.basename(src_path)
    name, ext = os.path.splitext(base)
    ts = timestamp_str()
    dst_name = f"{name}_{ts}{ext}"
    dst_path = os.path.join(target_dir, dst_name)

    try:
        shutil.copyfile(src_path, dst_path)
        print(f"[LOG COPY] WL скопирован: {dst_path}")
    except Exception as e:
        print(f"[LOG COPY] Ошибка копирования '{src_path}' -> '{dst_path}': {e}")

# =========================
# Обновление plates_summary
# =========================

def remove_processed_from_summary(summary_path, processed_plate_names):
    """
    Удаляет строки, соответствующие обработанным планшетам, из файла plates_summary.
    Сравнивает с и без расширения.
    """
    if not processed_plate_names:
        return

    proc_with_ext = set([n for n in processed_plate_names])
    proc_no_ext   = set([n.rsplit('.', 1)[0] if '.' in n else n for n in processed_plate_names])

    try:
        with open(summary_path, 'r', encoding='utf-8-sig', newline='') as f:
            rows = list(csv.reader(f, delimiter=';', skipinitialspace=True))
    except Exception as e:
        print(f"Не удалось прочитать {os.path.basename(summary_path)} для удаления обработанных: {e}")
        return

    kept = []
    for row in rows:
        if not row:
            kept.append(row)
            continue
        c1 = (row[0] or "").strip()
        c1_no_ext = c1.rsplit('.', 1)[0] if '.' in c1 else c1

        if c1.upper().startswith('PLATE'):
            kept.append(row)
            continue

        if (c1 in proc_with_ext) or (c1_no_ext in proc_no_ext):
            # удаляем обработанный
            continue
        kept.append(row)

    try:
        with open(summary_path, 'w', encoding='utf-8-sig', newline='') as f:
            writer = csv.writer(f, delimiter=';', lineterminator='\n')
            writer.writerows(kept)
        print(f"Обновлён {os.path.basename(summary_path)}: удалены обработанные планшеты ({len(proc_no_ext)} шт.)")
    except Exception as e:
        print(f"Не удалось обновить {os.path.basename(summary_path)}: {e}")

# =========================
# Работа с FLAGS.txt
# =========================

def resolve_flags_path(summary_dir_local, flags_path_cfg):
    """
    Определяет путь к FLAGS.txt:
      - если задан flags_path_cfg — используем его
      - иначе, если задан summary_dir_local — summary_dir_local/FLAGS.txt
      - иначе — ./FLAGS.txt
    """
    if flags_path_cfg:
        return flags_path_cfg
    if summary_dir_local:
        return os.path.join(summary_dir_local, "FLAGS.txt")
    return "FLAGS.txt"


def write_flag_line(flags_path, line_number_1based, value_str):
    """
    Записывает value_str в указанную строку (1-based) файла flags_path.
    При необходимости дополняет файл пустыми строками.
    """
    if not flags_path:
        return

    # Читаем существующие строки
    lines = []
    if os.path.exists(flags_path):
        try:
            with open(flags_path, 'r', encoding='utf-8') as f:
                lines = f.read().splitlines()
        except Exception as e:
            print(f"Не удалось прочитать {flags_path}: {e}")
            lines = []

    idx = max(1, int(line_number_1based)) - 1
    # Дополняем до нужной длины
    if len(lines) <= idx:
        lines.extend([""] * (idx + 1 - len(lines)))
    lines[idx] = str(value_str)

    try:
        with open(flags_path, 'w', encoding='utf-8', newline='\n') as f:
            f.write("\n".join(lines) + "\n")
        print(f"[FLAGS] Строка {line_number_1based} -> '{value_str}' ({flags_path})")
    except Exception as e:
        print(f"Не удалось записать {flags_path}: {e}")

# =========================
# Основной сценарий
# =========================

def main():
    errors = []

    # Пути из конфигурации
    TPLdir_local = globals().get('TPLdir', None)
    wl_dir_local = globals().get('wl_dir', None)
    summary_dir_local = globals().get('summary_dir', None)
    scan_csv_path = globals().get('outputdir', None)  # в Driver_config ожидается точный путь к scan.csv
    flags_path_cfg = globals().get('FLAGS_PATH', None)
    flags_path = resolve_flags_path(summary_dir_local, flags_path_cfg)
    logdir_cfg = globals().get('logdir', None)
    logdir_root = (
        os.path.dirname(logdir_cfg)
        if logdir_cfg and os.path.basename(logdir_cfg).startswith("log_")
        else logdir_cfg
    )

    # По умолчанию: 1-я, 2-я и 3-я строки FLAGS.txt = "0"
    try:
        write_flag_line(flags_path, 1, "0")
        write_flag_line(flags_path, 2, "0")
        write_flag_line(flags_path, 3, "0")
    except Exception:
        pass

    # Чтение scan.csv
    scan_data = {}
    try:
        if not scan_csv_path:
            raise ValueError("outputdir (путь к scan.csv) не задан в Driver_config.py.")
        if not os.path.isfile(scan_csv_path):
            raise FileNotFoundError(f"Файл scan.csv не найден: {scan_csv_path}")

        scan_data = read_scan_csv(
            scan_csv_path,
            delimiter=';',
            skip_header=True,
            rack_label_idx=SCAN_RACK_LABEL_IDX,
            position_idx=SCAN_POSITION_IDX,
            rack_type_idx=SCAN_RACK_TYPE_IDX
        )
        print("scan_data (barcode -> [RackLabel, Position, RackType]):")
        pprint(scan_data, width=120, compact=True)
    except Exception as e:
        errors.append(f"Ошибка чтения scan.csv: {e}")

    # Чтение последнего plates_summary
    summary_items = []
    summary_path = None
    summary_only_headers = False  # флаг «в summary только заголовок / пусто»
    try:
        if not TPLdir_local:
            raise ValueError("TPLdir не задан в Driver_config.py.")
        if not os.path.isdir(TPLdir_local):
            raise NotADirectoryError(f"Каталог TPLdir не найден: {TPLdir_local}")

        if not summary_dir_local:
            raise ValueError("summary_dir не задан в Driver_config.py.")
        if not os.path.isdir(summary_dir_local):
            raise NotADirectoryError(f"Каталог summary_dir не найден: {summary_dir_local}")

        summary_items, summary_path = read_latest_plates_summary(summary_dir_local, mask=PLATES_SUMMARY_MASK)
        print(f"\nИспользуется список планшетов из: {os.path.basename(summary_path)}")
        for i, (plate_name, pkey) in enumerate(summary_items, 1):
            print(f"  {i:>2}. {plate_name} -> {pkey}")

    except RuntimeError as e:
        # Это соответствует пустому/только заголовок
        print(f"[SUMMARY] {e}")
        summary_only_headers = True
    except Exception as e:
        errors.append(f"Ошибка чтения plates_summary: {e}")

    # Если summary содержит только заголовок — показать окно и записать флаг во 2-ю строку
    if summary_only_headers:
        # Показать окно "Все планшеты раскапаны."
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            try:
                messagebox.showinfo("Информация", "Все планшеты раскапаны.")
            finally:
                root.destroy()
        except Exception as e:
            print(f"[GUI FALLBACK] Не удалось показать окно 'Все планшеты раскапаны.': {e}")
        # Установить флаг во 2-ю строку = "1"
        try:
            write_flag_line(flags_path, 2, "1")
        except Exception:
            pass
        # Ничего больше не делаем
        if errors:
            print("\nОбнаружены ошибки:")
            for msg in errors:
                print(f"- {msg}")
        return

    # Делим на ELISA и DWP ПО ФАКТУ из purpose_dict
    non_dwp_items, dwp_items = [], []
    try:
        if summary_items:
            non_dwp_items, dwp_items = split_by_plate_kind(summary_items)
    except Exception as e:
        errors.append(f"Ошибка разделения по фактическому типу планшета: {e}")

    # Основная логика партий
    try:
        plate_labels = globals().get('PLATE_LABELS', None) or DEFAULT_PLATE_LABELS

        # Сначала ELISA
        if non_dwp_items:
            # Берём первые до 3 ELISA
            batch = non_dwp_items[:len(plate_labels)]
            print(f"\nК обработке отобраны ELISA (до {len(plate_labels)}): {len(batch)} шт.")

            wl_elisa_adw, elisa_processed_tpls, elisa_pos, elisa_rt, _dwp_warn = build_worklist_for_items(
                tpl_dir=TPLdir_local,
                items=batch,
                scan_data=scan_data,
                plate_labels=plate_labels,
                force_deepwell=False,
                show_gui=True
            )
            r_params_elisa = get_r_params("ELISA")
            wl_diluent = build_diluent_worklist_lines(elisa_pos, elisa_rt, r_params_elisa)

            # Сохраняем только A/D/W в WL_ELISA.gwl
            out_elisa = save_worklist(wl_elisa_adw, wl_dir_local, filename=WL_ELISA_FILENAME)
            print(f"ELISA WL сохранён: {out_elisa} (строк: {len(wl_elisa_adw)})")

            # Сохраняем R-строки отдельно в WL_diluent_ELISA.gwl (если есть)
            if wl_diluent:
                out_diluent = save_worklist(wl_diluent, wl_dir_local, filename=WL_DILUENT_FILENAME_ELISA)
                print(f"Diluent WL (ELISA) сохранён: {out_diluent} (строк: {len(wl_diluent)})")
                # Флаг: необходимость WL_diluent -> 1-я строка = "1"
                try:
                    write_flag_line(flags_path, 1, "1")
                except Exception:
                    pass
                # Копия WL_diluent в последнюю папку log_*
                _copy_wl_to_latest_logdir(out_diluent, logdir_root)

            # Копия WL ELISA в log_*
            _copy_wl_to_latest_logdir(out_elisa, logdir_root)

            # Удаляем из summary только обработанные ELISA
            if summary_path and elisa_processed_tpls:
                remove_processed_from_summary(summary_path, elisa_processed_tpls)

            # Перехода к DWP не было — 3-я строка должна быть "0"
            try:
                write_flag_line(flags_path, 3, "0")
            except Exception:
                pass

            # На этом запуске завершаем — никаких DWP в этой итерации
            return

        # Если ELISA нет — работаем с DWP
        if dwp_items:
            batch = dwp_items[:len(plate_labels)]
            print(f"\nК обработке отобраны DWP (до {len(plate_labels)}): {len(batch)} шт.")

            wl_dwp_adw, dwp_processed_tpls, dwp_pos, dwp_rt, dwp_warning_shown = build_worklist_for_items(
                tpl_dir=TPLdir_local,
                items=batch,
                scan_data=scan_data,
                plate_labels=plate_labels,
                force_deepwell=True,   # активирует предупреждение и фиксирует тип в GUI
                show_gui=True
            )
            r_params_dwp = get_r_params("DWP")
            wl_diluent = build_diluent_worklist_lines(dwp_pos, dwp_rt, r_params_dwp)

            # Сохраняем только A/D/W в WL_DWP.gwl
            out_dwp = save_worklist(wl_dwp_adw, wl_dir_local, filename=WL_DWP_FILENAME)
            print(f"DWP WL сохранён: {out_dwp} (строк: {len(wl_dwp_adw)})")

            # Сохраняем R-строки отдельно в WL_diluent_DWP.gwl (если есть)
            if wl_diluent:
                out_diluent = save_worklist(wl_diluent, wl_dir_local, filename=WL_DILUENT_FILENAME_DWP)
                print(f"Diluent WL (DWP) сохранён: {out_diluent} (строк: {len(wl_diluent)})")
                # Флаг: необходимость WL_diluent -> 1-я строка = "1"
                try:
                    write_flag_line(flags_path, 1, "1")
                except Exception:
                    pass
                # Копия WL_diluent в последнюю папку log_*
                _copy_wl_to_latest_logdir(out_diluent, logdir_root)

            # Копия WL DWP в log_*
            _copy_wl_to_latest_logdir(out_dwp, logdir_root)

            # Удаляем из summary только обработанные DWP
            if summary_path and dwp_processed_tpls:
                remove_processed_from_summary(summary_path, dwp_processed_tpls)

            # Флаг 3-й строки по факту показа окна
            try:
                write_flag_line(flags_path, 3, "1" if dwp_warning_shown else "0")
            except Exception:
                pass
        else:
            print("\nВ summary нет элементов для обработки.")
            # Здесь summary не пустой (иначе мы бы попали в ветку summary_only_headers),
            # но для текущей партии нет элементов — ничего не меняем.
            # 1-я и 2-я строки уже "0" по умолчанию.

    except Exception as e:
        errors.append(f"Ошибка формирования/сохранения Worklist: {e}")

    # Вывод ошибок если есть
    if errors:
        print("\nОбнаружены ошибки:")
        for msg in errors:
            print(f"- {msg}")


if __name__ == '__main__':
    main()
