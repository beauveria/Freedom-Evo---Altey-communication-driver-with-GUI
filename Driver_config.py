import socket
import time
import random
import logging
import sys

HOST = 'localhost'
PORT = 5702

# ASCII управляющие символы ASTM
STX = 0x02
ETX = 0x03
ETB = 0x17
EOT = 0x04
ENQ = 0x05
ACK = 0x06
NAK = 0x15
CR  = 0x0D
LF  = 0x0A

# Полный словарь назначений
purpose_dict = {
    'measG': ['Корь ig G ( ВекторБест)', '7', '10','90','RPRS'],
    'measM': ['Корь ig M ( ВекторБест)', '3', '10','90','RPRS'],
    'HelA': ['Хеликобактер ig A (Эколаб)', '7', '10','',''],
    'HelG': ['Хеликобактер Ig G (Эколаб)', '7', '10','',''],
    'EBM': ['Эпштейн Бар  VCA  ig M ( ВекторБест)', '3', '10', '90','RPRS'],
    'EBG': ['Эпштейн Бар  VCA  ig G ( ВекторБест)', '3', '10','90','RPRS'],
    'dsDNA': ['антитела к dsDNA ig G ( ВекторБест)', '7', '10','',''],
    'TglA': ['антитела к тканевой трансглутаминазе ig A ( ВекторБест)','7', '10','',''],
    'TglG': ['антитела к тканевой трансглутаминазе ig G( ВекторБест)', '7', '10','',''],
    'GlnA': ['антитела к глиадину ig A ( ВекторБест)', '7', '10','',''],
    'GlnG': ['антитела к глиадину ig G ( ВекторБест)', '7', '10','',''],
    'IgE': ['Общий ig E ( ВекторБест)', '7', '15','',''],
    'ClG': ['антитела к кардиолипину ig G ( DRG)', '8', '10','',''],
    'ClM': ['антитела к кардиолипину ig М (DRG)', '8', '10','',''],
    'ANA8': ['ANA-8-screen (DRG)', '5', '10','',''],
    'bGpnM': ['антитела к бета2 гликопротеину ig G ( DRG)', '8','10','',''],
    'bGpnG': ['антитела к бета2 гликопротеину ig М ( DRG)', '8', '10','',''],
    'PhlG': ['антитела к фосфолипидам  ig G ( DRG)', '8', '10','',''],
    'PhlM': ['антитела к фосфолипидам  ig М ( DRG)', '8', '10','',''],
    'bGpnscreen': ['антитела к  бета2 гликопротеину, скрининг ( ig A,M,G)   ( DRG)', '4', '10','',''],
    'ssDNA ': [' Антитела к ssDNA igG ( DRG)', '8', '10','',''],
    'antiCL': ['ДС-ИФА-АНТИ-КАРДИОЛИПИН _G_M_A', '7', '10','','']
}

# Настройка логирования в консоль
# См. базовую настройку и уровни: https://docs.python.org/3/howto/logging.html
# Обработчик потоков (консоль): https://docs.python.org/3/library/logging.handlers.html
logger = logging.getLogger("astm_server")
logger.setLevel(logging.DEBUG)
_console = logging.StreamHandler(sys.stdout)
_console.setLevel(logging.DEBUG)
_console.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))
logger.handlers.clear()
logger.addHandler(_console)

def _fmt_bytes(data: bytes, limit: int = 512) -> str:
    # Короткий удобный вывод: и как repr, и в hex (усечённый)
    if data is None:
        return "None"
    shown = data[:limit]
    hex_part = " ".join(f"{b:02X}" for b in shown)
    suffix = "" if len(data) <= limit else f" ... (+{len(data)-limit} bytes)"
    return f"repr={shown!r}, hex={hex_part}{suffix}"

def log_send(sock: socket.socket, data: bytes, note: str = ""):
    try:
        sock.sendall(data)  # Метод sendall гарантирует отправку всех данных или ошибку
        # Документация sendall: https://docs.python.org/3/library/socket.html
        prefix = f"Sent{f' ({note})' if note else ''}: "
        logger.debug(prefix + _fmt_bytes(data))
    except Exception as e:
        logger.error(f"Error on send{f' ({note})' if note else ''}: {e}")

def send_ack(sock):
    try:
        log_send(sock, bytes([ACK]), note="ACK")
    except Exception as e:
        logger.error(f"Error sending ACK: {e}")

def handle_client_connection(client_socket: socket.socket):
    buffer = bytearray()
    barcodes = []
    session_started = False
    first_enq_time = None
    header_ignored = False

    # Состояние парсера кадра
    in_frame = False
    collecting = False
    frame_num = None
    frame_payload = bytearray()
    awaiting_cs = 0  # ждём 2 символа checksum после ETX/ETB

    try:
        while True:
            # Таймаут: после первого ENQ требуем кадр в течение 30 секунд
            if session_started and first_enq_time is not None:
                deadline = first_enq_time + 30.0
                now = time.time()
                if now > deadline and len(buffer) == 0 and not in_frame:
                    logger.info("Session timeout after ENQ with no further frames")
                    break
                timeout = max(0.0, deadline - now)
                client_socket.settimeout(timeout)
            else:
                client_socket.settimeout(None)

            try:
                chunk = client_socket.recv(4096)
                # recv: https://docs.python.org/3/library/socket.html
                if not chunk:
                    logger.info("Client closed connection (recv returned empty)")
                    break
                logger.debug("Received: " + _fmt_bytes(chunk))
                buffer.extend(chunk)
            except socket.timeout:
                logger.warning("Socket timeout while waiting for data after ENQ")
                break

            # Побайтно обрабатываем буфер
            i = 0
            while i < len(buffer):
                b = buffer[i]
                # Управляющие вне кадра
                if not in_frame:
                    if b == ENQ:
                        session_started = True
                        if first_enq_time is None:
                            first_enq_time = time.time()
                        send_ack(client_socket)
                        i += 1
                        continue
                    if b == EOT:
                        # Конец передачи — отправить "ответ" и закрыть
                        try:
                            data = "ответ".encode("utf-8")
                            log_send(client_socket, data, note="final-reply")
                        except Exception as e:
                            logger.error(f"Error sending final reply: {e}")
                        return
                    if b == STX:
                        in_frame = True
                        collecting = False
                        frame_num = None
                        frame_payload.clear()
                        awaiting_cs = 0
                        i += 1
                        continue
                    else:
                        i += 1
                        continue

                # Внутри кадра
                if in_frame:
                    if frame_num is None:
                        frame_num = b  # ASCII цифра '0'..'7'
                        collecting = True
                        i += 1
                        continue

                    if awaiting_cs > 0:
                        awaiting_cs -= 1
                        i += 1
                        if awaiting_cs == 0:
                            # Отправляем ACK на каждый полученный кадр
                            send_ack(client_socket)

                            try:
                                text = frame_payload.decode('ascii', errors='ignore')
                            except Exception:
                                text = ""
                            # Игнорируем первую H-запись
                            if not header_ignored and text.startswith('H|'):
                                header_ignored = True
                                logger.debug("Ignored header record H|")
                            else:
                                if text.startswith('Q|'):
                                    fields = text.split('|')
                                    if len(fields) >= 3:
                                        barcode = fields[2]
                                        if barcode:
                                            barcodes.append(barcode)
                                            logger.debug(f"Parsed barcode from Q-record: {barcode!r}")

                            in_frame = False
                            collecting = False
                            frame_num = None
                            frame_payload.clear()
                            j = i
                            while j < len(buffer) and buffer[j] in (CR, LF):
                                j += 1
                            i = j
                        continue

                    if b == ETX or b == ETB:
                        awaiting_cs = 2
                        i += 1
                        continue
                    else:
                        frame_payload.append(b)
                        i += 1
                        continue

            if i >= len(buffer):
                buffer.clear()
            else:
                buffer[:] = buffer[i:]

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
