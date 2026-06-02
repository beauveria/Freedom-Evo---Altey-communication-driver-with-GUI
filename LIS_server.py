import socket
import time
import random
import logging
import sys

HOST = 'localhost'
PORT = 5702

# Управляющие символы ASTM (int)
STX = 0x02
ETX = 0x03
ETB = 0x17
EOT = 0x04
ENQ = 0x05
ACK = 0x06
NAK = 0x15
CR  = 0x0D
LF  = 0x0A

# Словарь назначений
purpose_dict = {
    'measG': ['Корь ig G ( ВекторБест)', '7', '10','90','RPRS'],
    'measM': ['Корь ig M ( ВекторБест)', '3', '10','90','RPRS'],
    'HelA': ['Хеликобактер ig A (Эколаб)', '7', '10','',''],
    'HelG': ['Хеликобактер Ig G (Эколаб)', '7', '10','',''],
    'EBM': ['Эпштейн Бар  VCA  ig M ( ВекторБест)', '3', '10', '90','RPRS'],
    'EBG': ['Эпштейн Бар  VCA  ig G ( ВекторБест)', '3', '10','90','RPRS'],
    'dsDNA': ['антитела к dsDNA ig G ( ВекторБест)', '7', '10','',''],
    'PONOS':['Дифтерия-Новатек', '6', '10','1000', 'Dil-NT']
    
}

# Логирование
logger = logging.getLogger("astm_server")
logger.setLevel(logging.DEBUG)
_console = logging.StreamHandler(sys.stdout)
_console.setLevel(logging.DEBUG)
_console.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
logger.handlers.clear()
logger.addHandler(_console)

def _fmt_bytes(data: bytes, limit: int = 512) -> str:
    if data is None:
        return "None"
    shown = data[:limit]
    hex_part = " ".join(f"{b:02X}" for b in shown)
    suffix = "" if len(data) <= limit else f" ... (+{len(data)-limit} bytes)"
    return f"repr={shown!r}, hex={hex_part}{suffix}"

def _b(x) -> bytes:
    if isinstance(x, bytes):
        return x
    if isinstance(x, int):
        return bytes([x])
    raise TypeError

bSTX = _b(STX); bETX = _b(ETX); bEOT = _b(EOT); bENQ = _b(ENQ); bACK = _b(ACK); bNAK = _b(NAK); bCR = _b(CR); bLF = _b(LF)

def log_send(sock: socket.socket, data: bytes, note: str = ""):
    try:
        sock.sendall(data)
        logger.debug(f"Sent{f' ({note})' if note else ''}: " + _fmt_bytes(data))
    except Exception as e:
        logger.error(f"Error on send{f' ({note})' if note else ''}: {e}")

def send_ack(sock: socket.socket):
    log_send(sock, bACK, note="ACK")

# ---- ASTM кадры ----
def astm_checksum(record_bytes: bytes, include_etx: bool = True) -> bytes:
    total = sum(record_bytes)
    if include_etx:
        total += bETX[0]
    low8 = total & 0xFF
    return f"{low8:02X}".encode("ascii")

def build_frame(frame_no: int, payload_ascii: str, include_etx_in_cs: bool = True) -> bytes:
    if not (0 <= frame_no <= 7):
        raise ValueError("frame_no 0..7")
    frame_no_b = bytes([ord('0') + frame_no])
    payload_b = payload_ascii.encode("ascii")
    cs = astm_checksum(frame_no_b + payload_b, include_etx=include_etx_in_cs)
    return bSTX + frame_no_b + payload_b + bETX + cs + bCR + bLF

def recv_expect_ack(sock: socket.socket, timeout: float = 5.0) -> bool:
    sock.settimeout(timeout)
    try:
        b = sock.recv(1)
        if not b:
            logger.warning("Client closed while waiting ACK")
            return False
        logger.debug("Recv 1B (ACK/NAK): " + _fmt_bytes(b))
        if b == bACK:
            return True
        if b == bNAK:
            logger.warning("Client NAK")
            return False
        logger.warning(f"Unexpected byte while waiting ACK: {b!r}")
        return False
    except socket.timeout:
        logger.warning("Timeout waiting ACK")
        return False
    except OSError as e:
        logger.warning(f"Socket error waiting ACK: {e}")
        return False

# ---- Ответная фаза после получения EOT клиента ----
def reply_after_client_eot(sock: socket.socket, barcodes: list[str], host_name: str = "HOST", timeout: float = 5.0):
    # Отправляем ENQ и ждём ACK
    logger.info("Reply phase: send ENQ -> wait for ACK")
    log_send(sock, bENQ, note="ENQ")
    if not recv_expect_ack(sock, timeout=timeout):
        logger.error("No ACK from client on ENQ; abort reply")
        return

    # Header (H|)
    ts = time.strftime("%Y%m%d%H%M%S")
    header = f"H|\\^&|||{host_name}^P|||||||P|1|{ts}|"
    frame_no = 1
    hf = build_frame(frame_no, header)
    log_send(sock, hf, note="H-frame")
    if not recv_expect_ack(sock, timeout=timeout):
        logger.error("No ACK for H-frame; abort reply")
        return

    # Собрать список названий назначений
    purpose_names = ['^^^'+ v for v in purpose_dict.keys()]
    if not purpose_names:
        purpose_names = ["Test A", "Test B", "Test C"]

    # Для каждого штрихкода: P + 2..3 O
    for bc in barcodes:
        frame_no = 2 if frame_no >= 7 else frame_no + 1
        p_rec = f"P|1|{bc}||||||U|||||||||||||||||||||||||||"
        pf = build_frame(frame_no, p_rec)
        log_send(sock, pf, note=f"P-frame for {bc}")
        if not recv_expect_ack(sock, timeout=timeout):
            logger.error(f"No ACK for P-frame (barcode={bc}); abort reply")
            return

        k = random.randint(2, 3)
        tests = random.sample(purpose_names, k=min(k, len(purpose_names)))
        order_idx = 1
        for test_name in tests:
            frame_no = 2 if frame_no >= 7 else frame_no + 1
            o_rec = f"O|{order_idx}|{bc}||^^^{test_name}|||||||A||||||||||||||O||||||"
            of = build_frame(frame_no, o_rec)
            log_send(sock, of, note=f"O-frame {order_idx} for {bc}")
            if not recv_expect_ack(sock, timeout=timeout):
                logger.error(f"No ACK for O-frame (barcode={bc}); abort reply")
                return
            order_idx += 1

    # Завершение передачи сервера
    log_send(sock, bEOT, note="EOT (server end)")
    logger.info("Reply phase completed")

# ---- Основной обработчик ----
def handle_client_connection(client_socket: socket.socket):
    # Параметры ожидания
    READ_SLICE_TIMEOUT = 1.0
    IDLE_TIMEOUT = 120.0

    buffer = bytearray()
    last_activity = time.time()

    # Парсер кадра
    in_frame = False
    frame_no = None
    payload = bytearray()
    awaiting_cs = 0

    header_ignored = False
    barcodes: list[str] = []

    logger.info("Session started, waiting for ENQ from client")

    try:
        while True:
            client_socket.settimeout(READ_SLICE_TIMEOUT)
            try:
                chunk = client_socket.recv(4096)
                if not chunk:
                    logger.info("Client closed connection")
                    break
                logger.debug("Received: " + _fmt_bytes(chunk))
                buffer.extend(chunk)
                last_activity = time.time()
            except socket.timeout:
                if (time.time() - last_activity) > IDLE_TIMEOUT and not buffer and not in_frame:
                    logger.info("Idle timeout, closing")
                    break
                continue

            i = 0
            while i < len(buffer):
                b = buffer[i]

                # ВНЕ КАДРА
                if not in_frame:
                    if b == ENQ:
                        # Клиент запросил передачу -> ACK
                        send_ack(client_socket)
                        i += 1
                        continue
                    if b == EOT:
                        # Клиент закончил передачу: старт ответной фазы
                        logger.info("Client EOT received — starting server reply")
                        # На время ответной фазы снимем таймауты
                        client_socket.settimeout(None)
                        try:
                            reply_after_client_eot(client_socket, barcodes, host_name="HOST", timeout=5.0)
                        except Exception as e:
                            logger.error(f"Reply phase error: {e}")
                        # После ответной фазы завершаем сессию
                        return
                    if b == STX:
                        in_frame = True
                        frame_no = None
                        payload.clear()
                        awaiting_cs = 0
                        i += 1
                        continue
                    # игнорировать CR/LF и шум
                    i += 1
                    continue

                # ВНУТРИ КАДРА
                if frame_no is None:
                    frame_no = b
                    i += 1
                    continue

                if awaiting_cs > 0:
                    awaiting_cs -= 1
                    i += 1
                    if awaiting_cs == 0:
                        # проглотим CR/LF
                        j = i
                        while j < len(buffer) and buffer[j] in (CR, LF):
                            j += 1
                        i = j

                        # кадр принят -> отправляем ACK
                        send_ack(client_socket)

                        # обработать payload
                        try:
                            text = payload.decode('ascii', errors='ignore')
                        except Exception:
                            text = ""
                        if text:
                            # Игнорируем первую H| запись из клиента, если нужно
                            if not header_ignored and text.startswith('H|'):
                                header_ignored = True
                                logger.debug("Ignored client H|")
                            else:
                                # Извлечение штрихкода из Q|
                                if text.startswith('Q|'):
                                    fields = text.split('|')
                                    # ожидаем Q|1||<barcode>|
                                    if len(fields) >= 4:
                                        bc = fields[3]  # позиция 3 — после Q|1||
                                        if bc:
                                            barcodes.append(bc)
                                            logger.debug(f"Barcode collected: {bc}")

                        # сброс состояния кадра
                        in_frame = False
                        frame_no = None
                        payload.clear()
                    continue

                if b == ETX or b == ETB:
                    awaiting_cs = 2
                    i += 1
                    continue

                payload.append(b)
                i += 1

            # очистка буфера
            if i >= len(buffer):
                buffer.clear()
            else:
                del buffer[:i]

    finally:
        try:
            client_socket.close()
            logger.info("Client socket closed")
        except Exception as e:
            logger.error(f"Error on closing client socket: {e}")

def start_server():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((HOST, PORT))
    server.listen(5)
    logger.info(f"Listening on {HOST}:{PORT}...")
    while True:
        client_sock, addr = server.accept()
        logger.info(f"Accepted connection from {addr}")
        handle_client_connection(client_sock)

if __name__ == "__main__":
    start_server()
import os
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from datetime import datetime

import sys
from pathlib import Path

desktop = Path.home() / "Desktop"
sys.path.insert(0, str(desktop))  # временно добавляем Desktop в пути поиска модулей

# ----------------------
# ASTM helpers: корректировка Q|seq и пересчет checksum
# ----------------------

def _q_seq_for_frame_no(frame_no_char: str) -> int:
    """
    Правило соответствия: 2Q->Q|1, 3Q->Q|2, ..., 7Q->Q|6, 0Q->Q|7
    """
    if frame_no_char == "0":
        return 7
    try:
        return int(frame_no_char) - 1  # '2'->1, ... '7'->6
    except Exception:
        return 1  # безопасное значение по умолчанию


def _astm_calc_checksum(frame_bytes_without_stx_and_without_crlf: bytes, include_etx: bool) -> str:
    """
    Рассчитать двухсимвольную HEX checksum для ASTM-кадра.
    На вход подается последовательность от <frame_no> включительно и до <ETX> ИСКЛЮЧИТЕЛЬНО,
    т.е. frame_bytes_without_stx_and_without_crlf = data[stx+1:etx].
    Если include_etx=True — добавляем 0x03 (ETX) к сумме.
    Возвращает строку из двух ASCII-символов верхнего регистра.
    """
    total = sum(frame_bytes_without_stx_and_without_crlf)
    if include_etx:
        total += 0x03  # ETX
    return f"{(total & 0xFF):02X}"


def _fix_q_seq_and_checksum(message: bytes, include_etx_in_checksum: bool = False) -> bytes:
    """
    Найти все STX..ETX кадры, и если кадр содержит Q-запись (начинается с 'Q|'),
    то заменить второе поле (после 'Q|') на значение, зависящее от номера кадра,
    после чего пересчитать checksum кадра.

    Формат кадра:
      STX (0x02)
      frame_no (ASCII '0'..'7')
      text (ASCII; напр. 'Q|1|2309513235|^^^ALL')
      ETX (0x03)
      CS1 CS2 (ASCII HEX)
      CR LF
    """
    data = bytearray(message)
    i = 0
    while True:
        # Найти STX
        stx = data.find(0x02, i)
        if stx < 0:
            break
        # Найти ETX
        etx = data.find(0x03, stx + 2)
        if etx < 0:
            break

        # Проверить, что после ETX есть 2 hex-символа и CR LF
        cs_start = etx + 1
        cs_end = cs_start + 2
        crlf_start = cs_end
        crlf_end = crlf_start + 2
        if crlf_end > len(data) or data[crlf_start:crlf_end] != b"\r\n":
            # Неполный/нестандартный кадр — пропускаем и двигаемся дальше
            i = etx + 1
            continue

        # Извлечь номер кадра
        if stx + 1 >= len(data):
            i = etx + 1
            continue
        frame_no_chr = chr(data[stx + 1])

        # Текст кадра — между (stx+2) и etx
        text_start = stx + 2
        if text_start > etx:
            i = etx + 1
            continue
        try:
            text_str = bytes(data[text_start:etx]).decode("ascii", errors="strict")
        except Exception:
            # Если не ASCII — пропускаем
            i = etx + 1
            continue

        # Интересуют именно кадры с Q-записью в начале
        if text_str.startswith("Q|"):
            parts = text_str.split("|")
            if len(parts) >= 3:
                # parts[0] == 'Q'; parts[1] — seq; parts[2] — barcode
                new_seq = str(_q_seq_for_frame_no(frame_no_chr))
                if parts[1] != new_seq:
                    parts[1] = new_seq
                    new_text = "|".join(parts)

                    # Пересобираем участок кадра: номер кадра + новый текст
                    new_frame_core = (frame_no_chr + new_text).encode("ascii")

                    # Пересчет checksum
                    new_cs = _astm_calc_checksum(
                        new_frame_core,
                        include_etx=include_etx_in_checksum
                    ).encode("ascii")

                    # Сохраняем хвост после CRLF, чтобы корректно пересобрать (на случай отличия длины)
                    tail = bytes(data[crlf_end:])
                    # Пересобираем весь кадр:
                    new_frame_bytes = b"\x02" + new_frame_core + b"\x03" + new_cs + b"\r\n"
                    # Заменим участок [stx:crlf_end) на new_frame_bytes
                    del data[stx:crlf_end]
                    data[stx:stx] = new_frame_bytes

                    # Сдвигаем индекс за только что вставленный кадр
                    i = stx + len(new_frame_bytes)
                    continue

        # Если не Q или не удалось изменить — идем дальше
        i = crlf_end

    return bytes(data)


try:
    from Driver_config import HOST, PORT, purpose_dict, TPLdir, logdir, outputdir, summary_dir
except:
    print('Не удалось загрузить конфиг')

from functions import (
    parse_csv_to_dict,
    make_builder_from_template,
    send_astm_requests,
    _log_info, _log_warn,
)


def compute_counts_by_test_name(purpose_dict: dict, desigs_by_barcode: dict[str, list[str]]) -> dict[str, int]:
    # Сопоставим код назначения -> имя теста
    code_to_name = {}
    for code, arr in (purpose_dict or {}).items():
        if not arr:
            continue
        code_norm = (str(code) or "").strip()
        if not code_norm:
            continue
        test_name = str(arr[0]).strip()
        if not test_name:
            continue
        code_to_name[code_norm] = test_name

    # Для каждого штрихкода — какие тесты встретились (по подстроке кода назначения)
    testnames_per_barcode: dict[str, set[str]] = {}
    for bc, desigs in (desigs_by_barcode or {}).items():
        seen = set()
        for d in desigs or []:
            text = d or ""
            for code_norm, test_name in code_to_name.items():
                if code_norm and code_norm in text:
                    seen.add(test_name)
        testnames_per_barcode[bc] = seen

    counts: dict[str, int] = {}
    for names in testnames_per_barcode.values():
        for name in names:
            counts[name] = counts.get(name, 0) + 1
    return counts


class LisClientGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Клиент ЛИС")
        self.root.geometry("560x260")
        self.root.minsize(520, 240)

        frm = ttk.Frame(self.root, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)

        self.btn_fetch = ttk.Button(frm, text="Получить данные из ЛИС", command=self.on_fetch)
        self.btn_fetch.grid(row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 8))

        self.status = ttk.Label(frm, text="Готово.", foreground="#444")
        self.status.grid(row=1, column=0, sticky="w", pady=(0, 8))

        # Формат Q — barcode в 3-м поле
        self.template = "Q|1|{barcode}|^^^ALL"

        # Данные обмена и расчетов
        self.desigs_by_barcode: dict[str, list[str]] = {}
        self.counts_by_test: dict[str, int] = {}

        # Для окна выбора тестов
        self._vars_by_name: dict[str, tk.BooleanVar] = {}

        # Планшеты: {test_name: [[bc1, bc2, ...], [bc...], ...]}
        self.plates_by_test: dict[str, list[list[str]]] = {}

        # Линейные задачи сканирования: [{'test_name', 'plate_index', 'barcodes', 'patients_count'}]
        self.scan_tasks: list[dict] = []
        # Результаты сканов: [{'plate_barcode', 'test_name', 'patients_count'}] в порядке задач
        self.scan_results: list[dict] = []
        self.scan_idx: int = 0

        # Элементы окна сканирования
        self.scan_win = None
        self.scan_progress_label = None
        self.scan_info_label = None
        self.scan_entry = None
        self.scan_btn = None
        self.scan_table = None  # Treeview для отображения сканов

        # Буфер логов (для последующей записи в txt)
        self._log_buffer: list[str] = []

        frm.columnconfigure(0, weight=1)

    # ----------------------
    # Логирование
    # ----------------------
    def _log(self, msg: str, level: str = "INFO"):
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{timestamp}] {level}: {msg}"
        self._log_buffer.append(line)
        try:
            if level == "WARN":
                _log_warn(msg)
            else:
                _log_info(msg)
        except Exception:
            pass

    # Удобный помощник для многострочных записей
    def _log_block(self, title: str, lines: list[str]):
        self._log(title)
        for ln in lines:
            self._log(f"  {ln}")

    def _ensure_logdir(self):
        try:
            os.makedirs(logdir, exist_ok=True)
            return True
        except Exception as e:
            # Нельзя создать logdir — но хотя бы зафиксируем это в буфере
            self._log(f"Не удалось создать каталог logdir '{logdir}': {e}", "WARN")
            return False

    def _flush_log_immediate(self):
        """
        Сохранить текущий буфер лога немедленно.
        Вызывается в сценариях раннего завершения (нет штрихкодов, нет назначений, ошибки).
        """
        try:
            if not self._ensure_logdir():
                return None
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = os.path.join(logdir, f"app_{ts}.txt")
            with open(path, "w", encoding="utf-8") as f:
                for line in self._log_buffer:
                    f.write(line + "\n")
            return path
        except Exception as e:
            # Последняя линия защиты — пытаемся хотя бы вывести в stdout информацию
            try:
                print("Не удалось сохранить лог:", e)
                for line in self._log_buffer:
                    print(line)
            except Exception:
                pass
            return None

    # ----------------------
    # Основной обмен с ЛИС
    # ----------------------
    def on_fetch(self):
        self.btn_fetch.config(state=tk.DISABLED)
        self._set_status("Обмен с ЛИС... пожалуйста, подождите")
        t = threading.Thread(target=self._fetch_worker, daemon=True)
        t.start()

    def _fetch_worker(self):
        try:
            file_path = outputdir
            barcode_dict = parse_csv_to_dict(file_path)
            barcodes = list(barcode_dict.keys())

            self._log(f"Загружено штрихкодов из {file_path}: {len(barcodes)}")

            if not barcode_dict:
                self._set_status("Нет штрихкодов в scan.csv")
                self._log("Нет штрихкодов в scan.csv", "WARN")
                # Ранний сброс лога
                self._flush_log_immediate()
                return

            # Подготовка билдера и логирование шаблона
            self._log(f"Актуальный шаблон запроса: {self.template}")
            # Базовый билдер строит кадр по шаблону, где Q|1|{barcode}|^^^ALL (в поле 2 пока '1').
            base_builder = make_builder_from_template(self.template, encoding="ascii")

            # Флаг для checksum (должен соответствовать параметру в send_astm_requests)
            include_etx_in_checksum = False

            # Обертка над билдером: правим Q|seq по номеру кадра и пересчитываем checksum.
            # Здесь же логируем процесс отправки (по штрихкоду).
            def builder(params: dict) -> bytes:
                bc = (params or {}).get("barcode", "")
                # Лог: готовим кадр к отправке
                self._log(f"SEND: подготовка сообщения для штрихкода {bc}")
                raw = base_builder(params)
                if isinstance(raw, str):
                    raw = raw.encode("ascii", errors="replace")
                fixed = _fix_q_seq_and_checksum(raw, include_etx_in_checksum=include_etx_in_checksum)
                # Лог: сообщение подготовлено (перед фактической отправкой сокетом)
                self._log(f"SEND: сообщение построено для {bc} (длина={len(fixed)} байт)")
                return fixed

            # Покажем превью из первых до 3 сообщений (без реальной отправки, чисто формат)
            preview_lines = []
            for bc in barcodes[:3]:
                try:
                    msg = builder({"barcode": bc})
                    # msg может быть байтами или строкой — приведем к строке
                    if isinstance(msg, bytes):
                        try:
                            msg = msg.decode("ascii", errors="replace")
                        except Exception:
                            msg = str(msg)
                    preview_lines.append(f"[PREVIEW] для {bc}: {msg}")
                except Exception as e:
                    preview_lines.append(f"[PREVIEW] для {bc}: ошибка построения — {e}")
            if preview_lines:
                self._log_block("Предпросмотр ASTM-сообщений (первые 3):", preview_lines)

            # Параметры соединения
            conn_params = [
                f"HOST={HOST}",
                f"PORT={PORT}",
                "timeout=8.0",
                "read_response=False",
                "recv_buf=8192",
                "send_header=True",
                "include_etx_in_checksum=False",
                "listen_after_eot=True",
                "idle_timeout_after_eot=25.0",
                "overall_timeout_after_eot=120.0",
            ]
            self._log_block("Параметры соединения с ЛИС:", conn_params)
            self._log_block("Штрихкоды для запроса:", [bc for bc in barcodes])

            # Дополнительный лог: поштучное объявление отправки
            for bc in barcodes:
                self._log(f"SEND: планируется отправка штрихкода {bc}")

            # Отправка запросов
            self._log("Отправка ASTM-запросов в ЛИС...")
            responses_by_barcode, desigs_by_barcode = send_astm_requests(
                barcode_dict,
                host=HOST,
                port=PORT,
                build_message=builder,
                timeout=8.0,
                read_response=False,
                recv_buf=8192,
                send_header=True,
                include_etx_in_checksum=False,
                listen_after_eot=True,
                idle_timeout_after_eot=25.0,
                overall_timeout_after_eot=120.0
            )
            self._log("Ответы от ЛИС получены (read_response=False — разбора кадров нет).")

            # Подробный разбор назначений
            self.desigs_by_barcode = desigs_by_barcode or {}
            count_barcodes_with_desigs = sum(1 for k, v in self.desigs_by_barcode.items() if v)
            self._log(f"Назначения от ЛИС: баркодов с назначениями = {count_barcodes_with_desigs} из {len(barcodes)}")

            detail_lines = []
            for bc, desigs in sorted(self.desigs_by_barcode.items()):
                if not desigs:
                    detail_lines.append(f"{bc}: назначений нет")
                else:
                    for d in desigs:
                        detail_lines.append(f"{bc}: {d}")
            if detail_lines:
                self._log_block("Назначения по штрихкодам:", detail_lines)

            # Подсчет по тестам
            self.counts_by_test = compute_counts_by_test_name(purpose_dict, self.desigs_by_barcode)
            self._log_block(
                "Итог по тестам (тест -> число баркодов):",
                [f"{name}: {cnt}" for name, cnt in sorted(self.counts_by_test.items(), key=lambda x: (-x[1], x[0].lower()))]
            )

            # Если назначений нет — сообщить пользователю, сохранить лог и завершить
            if not self.counts_by_test:
                self._set_status("Назначений не получено.")
                messagebox.showinfo("Результат", "Назначений не получено.")
                # Ранний сброс лога
                self._flush_log_immediate()
                return

            # Открыть выбор тестов
            self.root.after(0, self._open_checkboxes_window)
            self._set_status("Готово.")
        except Exception as e:
            self._log(f"Ошибка обмена: {e}", "WARN")
            self._set_status(f"Ошибка: {e}")
            # Ранний сброс лога при исключении
            self._flush_log_immediate()
        finally:
            self._re_enable()

    def _set_status(self, text: str):
        self.root.after(0, lambda: self.status.config(text=text))

    def _re_enable(self):
        self.root.after(0, lambda: self.btn_fetch.config(state=tk.NORMAL))

    # ----------------------
    # Вспомогательное
    # ----------------------
    @staticmethod
    def _chunk_list(items: list[str], size: int) -> list[list[str]]:
        if size <= 0:
            size = 1
        return [items[i:i + size] for i in range(0, len(items), size)]

    # По имени теста получить: код теста и число контролей (смещение от A1)
    @staticmethod
    def _get_code_and_controls_by_testname(test_name: str) -> tuple[str, int]:
        for code, arr in (purpose_dict or {}).items():
            if not arr:
                continue
            name0 = str(arr[0]).strip()
            if name0 == test_name:
                controls = 0
                if len(arr) > 1:
                    s = str(arr[1]).strip()
                    try:
                        controls = int(s)
                    except ValueError:
                        controls = 0
                return (str(code), controls)
        return ("", 0)

    # Индекс в 96-луночной пластине -> координата (A1..H12), с учетом начального смещения
    @staticmethod
    def _index_to_coord(start_offset: int, index_from_zero: int) -> str:
        cols = ["A", "B", "C", "D", "E", "F", "G", "H"]
        pos = start_offset + index_from_zero  # линейный индекс
        row = pos // 8 + 1                    # 1..12
        col_idx = pos % 8                     # 0..7
        return f"{cols[col_idx]}{row}"

    # ----------------------
    # Окно выбора тестов
    # ----------------------
    def _open_checkboxes_window(self):
        if not self.counts_by_test:
            # На всякий случай — повторный ранний сброс лога
            self._flush_log_immediate()
            messagebox.showinfo("Результат", "Назначений не получено.")
            return

        win = tk.Toplevel(self.root)
        win.title("Выбор тестов")
        win.geometry("560x640")
        win.minsize(520, 400)

        top = ttk.Frame(win, padding=(10, 10, 10, 0))
        top.pack(fill=tk.BOTH, expand=True)

        select_all_var = tk.BooleanVar(value=True)
        select_all_cb = ttk.Checkbutton(top, text="Выбрать всё", variable=select_all_var)
        select_all_cb.grid(row=0, column=0, sticky="w", pady=(0, 8))

        cont = ttk.Frame(top)
        cont.grid(row=1, column=0, sticky="nsew")
        top.rowconfigure(1, weight=1)
        top.columnconfigure(0, weight=1)

        canvas = tk.Canvas(cont, highlightthickness=0)
        scroll_y = ttk.Scrollbar(cont, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)

        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scroll_y.set)

        canvas.pack(side="left", fill="both", expand=True)
        scroll_y.pack(side="right", fill="y")

        vars_by_name: dict[str, tk.BooleanVar] = {}
        for i, (test_name, cnt) in enumerate(
            sorted(self.counts_by_test.items(), key=lambda x: (-x[1], x[0].lower()))
        ):
            var = tk.BooleanVar(value=True)
            text = f"{test_name} — {cnt} назначений"
            cb = ttk.Checkbutton(inner, text=text, variable=var)
            cb.grid(row=i, column=0, sticky="w", padx=(0, 8), pady=2)
            vars_by_name[test_name] = var

        def on_select_all(*_):
            val = select_all_var.get()
            for v in vars_by_name.values():
                v.set(val)

        select_all_var.trace_add("write", on_select_all)

        self._vars_by_name = vars_by_name

        bottom = ttk.Frame(win, padding=(10, 10))
        bottom.pack(fill=tk.X)

        def on_create():
            win.destroy()
            self._create_plates_from_selection()

        ttk.Button(bottom, text="Создать планшеты", command=on_create).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(bottom, text="Закрыть", command=win.destroy).pack(side=tk.RIGHT)

    # ----------------------
    # Формирование планшетов
    # ----------------------
    def _create_plates_from_selection(self):
        # 1) какие тесты выбраны
        selected_tests = [name for name, var in (self._vars_by_name or {}).items() if var.get()]
        if not selected_tests:
            messagebox.showwarning("Нет выбора", "Не выбраны тесты.")
            # Сохраним лог, на случай закрытия
            self._flush_log_immediate()
            return

        # 2) сопоставление код <-> имя из purpose_dict
        code_to_name: dict[str, str] = {}
        name_to_code: dict[str, str] = {}
        for code, arr in (purpose_dict or {}).items():
            if not arr:
                continue
            name = str(arr[0]).strip()
            code_norm = (str(code) or "").strip()
            if name and code_norm:
                code_to_name[code_norm] = name
                name_to_code.setdefault(name, code_norm)

        # 3) собрать штрихкоды по выбранным тестам
        barcodes_by_testname: dict[str, set[str]] = {name: set() for name in selected_tests}
        for bc, desigs in (self.desigs_by_barcode or {}).items():
            for text in (desigs or []):
                for code, test_name in code_to_name.items():
                    if test_name in selected_tests and code and code in text:
                        barcodes_by_testname[test_name].add(bc)

        # 4) считаем bc_per_plate и делим по планшетам
        self.plates_by_test = {}
        for test_name in selected_tests:
            code = name_to_code.get(test_name, "")
            if not code:
                self.plates_by_test[test_name] = []
                continue

            arr = purpose_dict.get(code, [])
            # arr[1] — число контролей (смещение от A1)
            controls = 0
            if len(arr) > 1:
                s = str(arr[1]).strip()
                try:
                    controls = int(s)
                except ValueError:
                    controls = 0
            bc_per_plate = max(1, 96 - controls)  # оставшиеся лунки

            bcs_sorted = sorted(barcodes_by_testname.get(test_name, set()))
            plates = self._chunk_list(bcs_sorted, bc_per_plate)
            self.plates_by_test[test_name] = plates

        total_plates = sum(len(v) for v in self.plates_by_test.values())
        self._log(f"Сформированы планшеты: всего {total_plates}")

        # 5) подготовить задачи сканирования и открыть окно
        self._prepare_scan_tasks()
        self._open_scanning_window()

    def _prepare_scan_tasks(self):
        self.scan_tasks = []
        self.scan_results = []
        self.scan_idx = 0

        # Стабильный порядок: по имени теста A..Z, по индексу планшета 1..N
        for test_name in sorted(self.plates_by_test.keys(), key=lambda s: s.lower()):
            plates = self.plates_by_test.get(test_name, [])
            for i, plate in enumerate(plates, start=1):
                self.scan_tasks.append({
                    "test_name": test_name,
                    "plate_index": i,
                    "barcodes": list(plate),
                    "patients_count": len(plate),
                })

    # ----------------------
    # Окно сканирования (с таблицей результатов)
    # ----------------------
    def _open_scanning_window(self):
        total = len(self.scan_tasks)
        if total == 0:
            messagebox.showinfo("Планшеты", "Нет сформированных планшетов для сканирования.")
            # Сохраним лог на всякий случай
            self._flush_log_immediate()
            return

        win = tk.Toplevel(self.root)
        self.scan_win = win
        win.title("Сканирование планшетов")
        win.geometry("720x420")
        win.minsize(700, 400)

        frm = ttk.Frame(win, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)

        self.scan_progress_label = ttk.Label(frm, text="", font=("", 11, "bold"))
        self.scan_progress_label.grid(row=0, column=0, sticky="w")

        self.scan_info_label = ttk.Label(frm, text="", foreground="#333")
        self.scan_info_label.grid(row=1, column=0, sticky="w", pady=(6, 10))

        entry_lbl = ttk.Label(frm, text="Отсканируйте штрихкод планшета и нажмите Enter:")
        entry_lbl.grid(row=2, column=0, sticky="w")

        entry_frame = ttk.Frame(frm)
        entry_frame.grid(row=3, column=0, sticky="ew", pady=(2, 10))
        entry_frame.columnconfigure(0, weight=1)

        self.scan_entry = ttk.Entry(entry_frame)
        self.scan_entry.grid(row=0, column=0, sticky="ew")
        self.scan_entry.bind("<Return>", self._on_scan_submit_event)

        self.scan_btn = ttk.Button(entry_frame, text="Подтвердить скан", command=self._on_scan_submit)
        self.scan_btn.grid(row=0, column=1, sticky="w", padx=(8, 0))

        # Таблица результатов (вместо консоли)
        table_frame = ttk.Frame(frm)
        table_frame.grid(row=4, column=0, sticky="nsew", pady=(8, 0))
        frm.rowconfigure(4, weight=1)
        frm.columnconfigure(0, weight=1)

        cols = ("plate_barcode", "test_name", "patients_count")
        self.scan_table = ttk.Treeview(table_frame, columns=cols, show="headings", height=8)
        self.scan_table.heading("plate_barcode", text="Штрихкод планшета")
        self.scan_table.heading("test_name", text="Тест")
        self.scan_table.heading("patients_count", text="Кол-во пациентов")

        self.scan_table.column("plate_barcode", width=220, anchor="w")
        self.scan_table.column("test_name", width=240, anchor="w")
        self.scan_table.column("patients_count", width=140, anchor="center")

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.scan_table.yview)
        self.scan_table.configure(yscrollcommand=vsb.set)
        self.scan_table.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        # Кнопки внизу
        bottom = ttk.Frame(win, padding=(0, 8, 0, 0))
        bottom.pack(fill=tk.X)
        ttk.Button(bottom, text="Отмена", command=self._cancel_and_close).pack(side=tk.RIGHT)

        self._update_scan_view()
        self.scan_entry.focus_set()

    def _update_scan_view(self):
        # Обновление заголовков для текущей задачи
        total = len(self.scan_tasks)
        idx = self.scan_idx
        if idx >= total:
            if self.scan_win and self.scan_win.winfo_exists():
                self.scan_progress_label.config(text=f"Готово: отсканировано {total} из {total}")
                self.scan_info_label.config(text="Все планшеты отсканированы.")
                self.scan_entry.config(state="disabled")
                self.scan_btn.config(state="disabled")
            # Генерация TPL-файлов, CSV, LOG и завершение работы
            self._generate_all_files_and_exit()
            return

        task = self.scan_tasks[idx]
        test_name = task["test_name"]
        plate_index = task["plate_index"]
        patients_count = task["patients_count"]

        self.scan_progress_label.config(text=f"Планшет {idx + 1} из {total}")
        self.scan_info_label.config(
            text=f"Тест: {test_name}\nПланшет: {plate_index}\nКоличество пациентов: {patients_count}"
        )
        self.scan_entry.delete(0, tk.END)

    def _on_scan_submit_event(self, *_):
        self._on_scan_submit()

    def _on_scan_submit(self):
        code = (self.scan_entry.get() or "").strip()
        if not code:
            messagebox.showwarning("Пустое значение", "Пожалуйста, отсканируйте штрихкод планшета.")
            return

        idx = self.scan_idx
        if idx >= len(self.scan_tasks):
            return

        task = self.scan_tasks[idx]
        test_name = task["test_name"]
        patients_count = task["patients_count"]

        # Сохраняем результат
        rec = {
            "plate_barcode": code,
            "test_name": test_name,
            "patients_count": patients_count,
        }
        self.scan_results.append(rec)
        self._log(f"SCAN: plate={code} | test={test_name} | patients={patients_count}")

        # Добавляем строку в таблицу
        self.scan_table.insert("", "end", values=(code, test_name, patients_count))

        # Следующий планшет
        self.scan_idx += 1
        self._update_scan_view()

    # ----------------------
    # Генерация файлов и завершение
    # ----------------------
    def _generate_all_files_and_exit(self):
        try:
            os.makedirs(TPLdir, exist_ok=True)
        except Exception as e:
            self._log(f"Не удалось создать каталог TPLdir '{TPLdir}': {e}", "WARN")
            messagebox.showerror("Ошибка", f"Не удалось создать каталог TPLdir:\n{TPLdir}\n{e}")
            # Даже при ошибке — сохранить лог
            self._flush_log_immediate()
            self._safe_exit()
            return

        try:
            os.makedirs(logdir, exist_ok=True)
        except Exception as e:
            self._log(f"Не удалось создать каталог logdir '{logdir}': {e}", "WARN")
            messagebox.showerror("Ошибка", f"Не удалось создать каталог logdir:\n{logdir}\n{e}")
            # Даже при ошибке — попытаться сохранить лог
            self._flush_log_immediate()
            self._safe_exit()
            return

        created_tpl = []
        errors = []

        # Генерация TPL — соответствие index tasks <-> scans
        for i, task in enumerate(self.scan_tasks):
            if i >= len(self.scan_results):
                msg = f"Нет скана для теста {task['test_name']} (планшет {task['plate_index']})"
                errors.append(msg)
                self._log(msg, "WARN")
                continue

            plate_barcode = self.scan_results[i]["plate_barcode"]
            test_name = task["test_name"]
            patient_barcodes = task["barcodes"]
            _, controls_offset = self._get_code_and_controls_by_testname(test_name)

            try:
                path = self._write_tpl_file(
                    dir_path=TPLdir,
                    filename_base=plate_barcode,
                    patient_barcodes=patient_barcodes,
                    controls_offset=controls_offset
                )
                created_tpl.append(path)
                self._log(f"TPL создан: {path}")
            except Exception as e:
                msg = f"{plate_barcode}: ошибка записи TPL — {e}"
                errors.append(msg)
                self._log(msg, "WARN")

        # CSV-итог: plate_barcode;test_code;test_name (в TPLdir)
        try:
            csv_path = self._write_csv_summary(TPLdir)
            self._log(f"CSV создан: {csv_path}")
        except Exception as e:
            errors.append(f"Ошибка записи CSV: {e}")
            self._log(f"Ошибка записи CSV: {e}", "WARN")

        # Лог-файл в logdir
        try:
            log_path = self._write_txt_log(logdir)
            self._log(f"Лог сохранен: {log_path}")
        except Exception as e:
            errors.append(f"Ошибка записи лога: {e}")
            self._log(f"Ошибка записи лога: {e}", "WARN")
            # Попробуем хотя бы сбросить буфер лога вне планового пути
            self._flush_log_immediate()

        if errors:
            messagebox.showwarning("Завершено с ошибками", "Часть файлов не создана. Подробности в логах.")
        # Закрыть приложение
        self._safe_exit()

    def _write_tpl_file(self, dir_path: str, filename_base: str, patient_barcodes: list[str], controls_offset: int) -> str:
        # Имя файла: штрихкод планшета + .TPL
        filename = f"{filename_base}.TPL"
        path = os.path.join(dir_path, filename)

        # Формат даты/времени: DD-MM-YY и HH-MM-SS
        now = datetime.now()
        date_str = now.strftime("%d-%m-%y")
        time_str = now.strftime("%H-%M-%S")

        lines = []
        lines.append(f"H;{date_str};{time_str};")
        # D;0;{barcode};{coord};1.000;
        for idx, bc in enumerate(patient_barcodes):
            coord = self._index_to_coord(controls_offset, idx)
            lines.append(f"D;0;{bc};{coord};1.000;")
        lines.append("L;")

        data = "\n".join(lines) + "\n"

        with open(path, "w", encoding="utf-8") as f:
            f.write(data)

        return path

    def _write_csv_summary(self, out_dir: str) -> str:
        # CSV с соответствием: plate_barcode;test_code;test_name
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(out_dir, f"{summary_dir}plates_summary_{ts}.csv")

        rows = ["plate_barcode;test_code;test_name"]
        for rec in self.scan_results:
            test_name = rec["test_name"]
            plate_barcode = rec["plate_barcode"]
            test_code, _ = self._get_code_and_controls_by_testname(test_name)
            rows.append(f"{plate_barcode};{test_code};{test_name}")

        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write("\n".join(rows) + "\n")

        return path

    def _write_txt_log(self, out_dir: str) -> str:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(out_dir, f"app_{ts}.txt")
        buf = list(self._log_buffer)
        with open(path, "w", encoding="utf-8") as f:
            for line in buf:
                f.write(line + "\n")
        return path

    def _cancel_and_close(self):
        self._log("Пользователь отменил сканирование", "WARN")
        # Сохраним лог
        self._flush_log_immediate()
        self._safe_exit()

    def _safe_exit(self):
        try:
            if self.scan_win and self.scan_win.winfo_exists():
                self.scan_win.destroy()
        except Exception:
            pass
        try:
            self.root.after(50, self.root.destroy)
        except Exception:
            pass


def main():
    root = tk.Tk()
    app = LisClientGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
