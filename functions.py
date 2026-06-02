import csv
import socket
import sys
import time
import datetime
from typing import Callable, Dict, Optional, Tuple
import re
from collections import defaultdict
import sys
from pathlib import Path

desktop = Path.home() / "Desktop"
sys.path.insert(0, str(desktop))  # временно добавляем Desktop в пути поиска модулей

# теперь модуль config.py на Desktop виден как обычный модуль "config"
from Driver_config import * 

# ------------- логирование -------------
def _fmt_bytes(data: Optional[bytes], limit: int = 512) -> str:
    if data is None:
        return "None"
    shown = data[:limit]
    hex_part = " ".join(f"{b:02X}" for b in shown)
    suffix = "" if len(data) <= limit else f" ... (+{len(data)-limit} bytes)"
    return f"repr={shown!r}, hex={hex_part}{suffix}"

def _log_send(note: str, data: bytes):
    print(f"[SEND]{f' {note}' if note else ''}: {_fmt_bytes(data)}")

def _log_recv(note: str, data: Optional[bytes]):
    print(f"[RECV]{f' {note}' if note else ''}: {_fmt_bytes(data)}")

def _log_info(msg: str):
    print(f"[INFO] {msg}")

def _log_warn(msg: str):
    print(f"[WARN] {msg}", file=sys.stderr)

def _log_err(msg: str):
    print(f"[ERR ] {msg}", file=sys.stderr)

# ------------- утилиты символов -------------
def _b(x) -> bytes:
    if isinstance(x, bytes):
        return x
    if isinstance(x, int):
        return bytes([x])
    raise TypeError(f"Control symbol should be int or bytes, got {type(x)}")

bSTX = _b(STX)
bETX = _b(ETX)
bEOT = _b(EOT)
bENQ = _b(ENQ)
bACK = _b(ACK)
bNAK = _b(NAK)
bCR  = _b(CR)
bLF  = _b(LF)

# ------------- CSV парсер -------------
def parse_csv_to_dict(file_path):
    result_dict = {}
    with open(file_path, mode='r', newline='') as csvfile:
        csv_reader = csv.reader(csvfile, delimiter=';')
        for row in csv_reader:
            if len(row) > 6:
                barcode = row[6]
                if '$$' in barcode:
                    continue
                if barcode:
                    value_list = [row[4], row[2]]
                    result_dict[barcode] = value_list
    return result_dict

# ------------- ASTM утилиты -------------
def astm_checksum(record_bytes: bytes, include_etx: bool = True) -> bytes:
    """
    Контрольная сумма ASTM: 2 ASCII-HEX (верхний регистр).
    По договорённости считаем сумму по record_bytes; при include_etx=True — добавляем байт ETX.
    """
    total = sum(record_bytes)
    if include_etx:
        total += bETX[0]
    low8 = total & 0xFF
    return f"{low8:02X}".encode("ascii")

def frame_astm(frame_no: int, payload: bytes, *, include_etx_in_cs: bool = True) -> bytes:
    """
    Кадр ASTM: STX + <frame_no ASCII '1'..'7'> + payload + ETX + CS(2HEX) + CR + LF
    Важно: checksum считается по (frame_no_byte + payload), ETX включается опционально.
    """
    if not (0 <= frame_no <= 7):
        raise ValueError("frame_no must be in range 0..7")
    frame_no_byte = bytes([ord('0') + frame_no])
    cs = astm_checksum(frame_no_byte + payload, include_etx=include_etx_in_cs)
    return bSTX + frame_no_byte + payload + bETX + cs + bCR + bLF

def send_and_expect(sock: socket.socket, data: bytes, *, expect: Optional[bytes] = None, timeout: float = 5.0) -> Optional[bytes]:
    _log_send("raw", data)
    sock.sendall(data)
    if expect is None:
        return None
    sock.settimeout(timeout)
    try:
        b = sock.recv(1)
        if b == b'':
            _log_warn("Peer closed connection while waiting 1 byte")
            return None
        _log_recv("expect-1byte", b)
        return b
    except (ConnectionAbortedError, ConnectionResetError, OSError) as e:
        _log_warn(f"Socket aborted while waiting 1 byte: {e}")
        return None
    except socket.timeout:
        _log_warn("Timeout waiting for single-byte response")
        return None

# ------------- пост-EOT слушатель -------------
def _listen_after_eot(
    sock: socket.socket,
    *,
    idle_timeout: float = 10.0,
    overall_timeout: Optional[float] = 60.0,
    known_barcodes: Optional[set[str]] = None,
) -> Dict[str, list]:
    """
    После EOT ждём ответ от сервера (ASTM): ENQ/ACK и кадры STX ... ETX CS CR LF.
    Из каждого payload берём строки, содержащие '^^^', и извлекаем назначение
    (с '^^^' до конца строки). Сопоставляем строку баркоду по вхождению barcода
    в строку. Возвращаем {barcode: [назначения]}.
    """
    designations_by_barcode: Dict[str, list] = defaultdict(list)
    buf = bytearray()
    in_frame = False
    frame_no: Optional[int] = None
    payload = bytearray()
    awaiting_cs = 0
    last_data_ts = time.time()
    start_ts = last_data_ts

    def send_ack_silent():
        try:
            _log_send("ACK (post-EOT)", bACK)
            sock.sendall(bACK)
        except OSError as e:
            _log_warn(f"Failed to send ACK (post-EOT): {e}")
            raise

    sock.settimeout(1.0)
    _log_info("Listening after EOT: ASTM mode (ENQ/frames/ACK)")

    while True:
        now = time.time()
        if overall_timeout is not None and (now - start_ts) > overall_timeout:
            _log_info("Stop listening: overall timeout")
            break
        if (now - last_data_ts) > idle_timeout and not buf and not in_frame:
            _log_info("Stop listening: idle timeout")
            break

        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            continue
        except OSError as e:
            _log_warn(f"Socket error in post-EOT listen: {e}")
            break

        if not chunk:
            _log_info("Peer closed connection (post-EOT)")
            break

        _log_recv("post-EOT recv", chunk)
        last_data_ts = time.time()
        buf.extend(chunk)

        i = 0
        while i < len(buf):
            b = buf[i]

            if not in_frame:
                if b == bENQ[0]:
                    send_ack_silent()
                    i += 1
                    continue
                if b == bSTX[0]:
                    in_frame = True
                    frame_no = None
                    payload.clear()
                    awaiting_cs = 0
                    i += 1
                    continue
                if b in (bCR[0], bLF[0]):
                    i += 1
                    continue
                i += 1
                continue

            if frame_no is None:
                frame_no = b  # ASCII '0'..'7'
                i += 1
                continue

            if awaiting_cs > 0:
                awaiting_cs -= 1
                i += 1
                if awaiting_cs == 0:
                    # проглатываем CR/LF после CS
                    j = i
                    while j < len(buf) and buf[j] in (bCR[0], bLF[0]):
                        j += 1
                    i = j

                    # ACK за кадр
                    try:
                        send_ack_silent()
                    except OSError:
                        return designations_by_barcode

                    # Обработка payload
                    try:
                        text = payload.decode("ascii", errors="ignore")
                    except Exception:
                        text = ""

                    if text:
                        _log_info(f"Frame payload: {text}")
                        for line in text.splitlines():
                            if '^^^' not in line:
                                continue
                            m = re.search(r'(\^\^\^[^\r\n]*)', line)
                            if not m:
                                continue
                            designation = m.group(1)

                            matched_bc: Optional[str] = None
                            if known_barcodes:
                                for bc in known_barcodes:
                                    if bc and bc in line:
                                        matched_bc = bc
                                        break
                            if matched_bc:
                                designations_by_barcode[matched_bc].append(designation)
                                _log_info(f"Saved designation for {matched_bc}: {designation!r}")
                            else:
                                _log_info(f"Designation found but no barcode matched in line: {line!r}")

                    in_frame = False
                    frame_no = None
                    payload.clear()
                continue

            if b == bETX[0]:
                awaiting_cs = 2
                i += 1
                continue

            payload.append(b)
            i += 1

        if i >= len(buf):
            buf.clear()
        else:
            del buf[:i]

    return designations_by_barcode



# ------------- основной обмен -------------
def send_astm_requests(
    barcode_dict: Dict[str, list],
    host: str,
    port: int,
    build_message: Callable[[str], bytes],
    *,
    timeout: float = 5.0,
    read_response: bool = True,
    recv_buf: int = 8192,
    send_header: bool = True,
    header_timestamp: Optional[datetime.datetime] = None,
    include_etx_in_checksum: bool = True,
    listen_after_eot: bool = True,
    idle_timeout_after_eot: float = 10.0,
    overall_timeout_after_eot: Optional[float] = 60.0,
) -> Tuple[Dict[str, Optional[bytes]], Dict[str, list]]:
    """
    Делает ENQ→ACK, при необходимости шлёт заголовок H, затем кадры Q по штрихкодам, затем EOT.
    После EOT — слушает строки, отправляет ACK, собирает строки с '^^^'.
    Возвращает (ответы по штрихкодам, словарь {barcode: [назначения]}).
    """
    responses_by_barcode: Dict[str, Optional[bytes]] = {}
    designations_by_barcode: Dict[str, list] = {}

    _log_info(f"Connecting to {host}:{port} (timeout={timeout}s)")
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        _log_info("TCP connection established")

        # 1) ENQ → ожидаем ACK
        _log_info("Handshake: ENQ -> wait for ACK")
        enq_resp = send_and_expect(sock, bENQ, expect=bACK, timeout=timeout)
        if enq_resp != bACK:
            _log_warn("No ACK for ENQ — aborting before frames")
            return responses_by_barcode, designations_by_barcode

        # 2) Заголовок (кадр H)
        if send_header:
            ts = header_timestamp or datetime.datetime.now()
            header_text = f"H|^&|||I_am_Driver|||||||||{ts.strftime('%Y-%m-%d %H:%M:%S.%f')}|"
            header_payload = header_text.encode("ascii")
            header_frame = frame_astm(1, header_payload, include_etx_in_cs=include_etx_in_checksum)

            _log_info("Sending header frame")
            _log_send("ASTM header", header_frame)
            sock.sendall(header_frame)

            try:
                r = sock.recv(1)
                if r == b'':
                    _log_warn("Peer closed after header frame")
                    r = None
                else:
                    _log_recv("ACK/NAK for header", r)
            except (ConnectionAbortedError, ConnectionResetError, OSError) as e:
                _log_warn(f"Socket aborted waiting ACK/NAK for header: {e}")
                r = None
            except socket.timeout:
                _log_warn("Timeout waiting for ACK/NAK for header")
                r = None

            if r != bACK:
                if r == bNAK:
                    raise RuntimeError("LIS returned NAK for header frame.")
                _log_warn("No ACK for header — aborting before barcode frames")
                return responses_by_barcode, designations_by_barcode

        # 3) Кадры Q для всех штрихкодов
        frame_no = 2  # начнём с '2'
        for barcode in barcode_dict.keys():
            body: bytes = build_message(barcode)  # должен вернуть b"Q|..."
            if not isinstance(body, (bytes, bytearray)):
                raise TypeError("build_message(barcode) must return bytes.")

            frame = frame_astm(frame_no, bytes(body), include_etx_in_cs=include_etx_in_checksum)
            _log_info(f"Sending frame for barcode={barcode} (frame_no={frame_no})")
            _log_send("ASTM body", frame)
            try:
                sock.sendall(frame)
            except (ConnectionAbortedError, ConnectionResetError, OSError) as e:
                _log_warn(f"Send failed for barcode {barcode}: {e}")
                break

            try:
                r = sock.recv(1)
                if r == b'':
                    _log_warn(f"Peer closed before ACK/NAK for barcode {barcode}")
                    break
                _log_recv("ACK/NAK for frame", r)
            except (ConnectionAbortedError, ConnectionResetError, OSError) as e:
                _log_warn(f"Socket aborted waiting ACK/NAK (barcode={barcode}): {e}")
                break
            except socket.timeout:
                _log_warn(f"Timeout waiting for ACK/NAK (barcode={barcode})")
                r = None

            if r != bACK:
                if r == bNAK:
                    raise RuntimeError(f"LIS returned NAK (barcode={barcode}).")
                _log_warn(f"No ACK for frame (barcode={barcode}) — stop sending further")
                break

            if read_response:
                try:
                    sock.settimeout(timeout)
                    resp = sock.recv(recv_buf)
                    if resp == b'':
                        _log_warn("Peer closed while reading payload")
                        resp = None
                    _log_recv(f"LIS payload after frame (barcode={barcode})", resp)
                except socket.timeout:
                    resp = None
                    _log_warn(f"Timeout reading LIS payload after frame (barcode={barcode})")
                except (ConnectionAbortedError, ConnectionResetError, OSError) as e:
                    resp = None
                    _log_warn(f"Socket aborted on payload read (barcode={barcode}): {e}")
                responses_by_barcode[barcode] = resp
            else:
                responses_by_barcode[barcode] = None

            # Следующий номер кадра (циклически 1..7)
            frame_no = 1 if frame_no >= 7 else frame_no + 1

        # 4) Отправляем EOT
        _log_info("Sending EOT")
        try:
            _log_send("raw", bEOT)
            sock.sendall(bEOT)
        except (ConnectionAbortedError, ConnectionResetError, OSError) as e:
            _log_warn(f"Failed to send EOT: {e}")

        # 5) Слушаем после EOT
        if listen_after_eot:
            designations_by_barcode = _listen_after_eot(
                sock,
                idle_timeout=idle_timeout_after_eot,
                overall_timeout=overall_timeout_after_eot,
                known_barcodes=set(barcode_dict.keys()),
            )

    _log_info("Session completed")
    return responses_by_barcode, designations_by_barcode

# ------------- билдер сообщений -------------
def make_builder_from_template(template: str, encoding: str = "ascii") -> Callable[[str], bytes]:
    def _build(barcode: str) -> bytes:
        msg = template.format(barcode=barcode)
        return msg.encode(encoding)
    return _build


