"""Desktop console: source selection, phone pairing and explicit OS-control mode."""
import threading
import time
import tkinter as tk
from tkinter import ttk
from urllib.parse import urlsplit

import qrcode
from cv2_enumerate_cameras import enumerate_cameras
from PIL import Image, ImageDraw, ImageTk

from controls import Controller, PROFILES
from gestures import CONTROL_LABELS, TemporalGate, classify_control, cv2, detect, detector, load_sample
from phone_camera import PhoneCamera, MAX_FRAME_SIDE

BG, PANEL, CARD = '#0b1220', '#121e30', '#1b2b42'
FG, MUTED, ACCENT, ORANGE = '#eaf1fa', '#96a9c2', '#56dfc0', '#ffbc77'
CHAINS = ([0,1,2,3,4], [0,5,6,7,8], [5,9,10,11,12], [9,13,14,15,16],
          [13,17,18,19,20], [17,0])


class Webcam:
    """Open, read and release the device on the same worker thread."""
    def __init__(self, index):
        self.index = index
        self.capture = None

    def latest(self, sequence):
        if self.capture is None:
            self.capture = cv2.VideoCapture(self.index, cv2.CAP_DSHOW)
            if not self.capture.isOpened():
                raise RuntimeError('Веб-камера недоступна. Проверьте доступ или выберите другое устройство.')
        ok, frame = self.capture.read()
        if not ok or frame is None or not frame.size:
            raise RuntimeError('Нет кадра с веб-камеры. Подключите устройство повторно.')
        return sequence + 1, time.monotonic(), frame

    def close(self):
        if self.capture is not None:
            self.capture.release()
            self.capture = None


class Worker:
    def __init__(self, source, demo=False, mirror=True):
        self.source, self.demo, self.mirror = source, demo, mirror
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.packet = None
        self.error = ''
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        sequence = -1
        start = time.monotonic()
        stamp = -1
        keys = ('right_hands', 'ok', 'victory', 'thumb_up', 'fist', 'pointing_up')
        try:
            with detector(video=True) as model:
                while not self.stop.is_set():
                    if self.demo:
                        key = keys[int((time.monotonic()-start)/2.5) % len(keys)]
                        frame = load_sample(key)
                        captured = time.monotonic()
                    else:
                        data = self.source.latest(sequence)
                        if data is None:
                            self.stop.wait(.01)
                            continue
                        sequence, captured, frame = data
                        if time.monotonic()-captured > 1.:
                            continue
                        if self.mirror:
                            frame = cv2.flip(frame, 1)
                    h, w = frame.shape[:2]
                    if max(h, w) > MAX_FRAME_SIDE:
                        scale = MAX_FRAME_SIDE / max(h, w)
                        frame = cv2.resize(frame, (round(w*scale), round(h*scale)))
                    stamp = max(stamp+1, int((time.monotonic()-start)*1000))
                    points = detect(model, frame, stamp)
                    label = classify_control(points)
                    with self.lock:
                        self.packet = frame, points, label, captured, time.monotonic()
                    if self.demo:
                        self.stop.wait(.055)
        except Exception as exc:
            self.error = str(exc) or 'Ошибка обработки видео'
        finally:
            if isinstance(self.source, Webcam):
                self.source.close()

    def take(self):
        with self.lock:
            packet, self.packet = self.packet, None
            return packet

    def close(self):
        self.stop.set()
        if isinstance(self.source, Webcam):
            self.thread.join(timeout=.5)


class App:
    WEBCAM, PHONE, DEMO = 'Веб-камера', 'Телефон · QR / Wi-Fi', 'Демонстрация'
    SOURCE_NAMES = (WEBCAM, PHONE, DEMO)

    def __init__(self, root, demo=False, phone=False, adapter=None, webcam=None):
        self.root = root
        self.controller = Controller(adapter)
        self.closing = False
        self.tick_id = None
        self.controller.pause()
        self.gate = TemporalGate()
        self.worker = None
        self.phone = None
        self.last_packet = self.last_capture = 0.
        self.f8_was_down = False
        self.demo = False
        self.fps = 0.
        self.frame_image = None
        self.qr_image = None
        self.addresses = []
        root.title('Жестофуфелинатор — управление жестами')
        root.geometry('1400x900')
        root.minsize(1120, 780)
        root.configure(bg=BG)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.style()
        self.build()
        self.cameras = []
        self.initial_camera = webcam
        self.source_kind.set(self.DEMO if demo else self.PHONE if phone else self.WEBCAM)
        self.select_source()
        root.bind('<Escape>', self.on_escape)
        if not self.controller.adapter.supported:
            root.bind('<F8>', lambda _: self.toggle_control())
        self.tick_id = root.after(30, self.tick)
        if demo or phone or webcam is not None:
            root.after(200, self.connect)

    def style(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', background=PANEL, foreground=FG, font=('Segoe UI', 10))
        style.configure('TCombobox', fieldbackground=CARD, background=CARD, foreground=FG,
                        arrowcolor=ACCENT, padding=8, borderwidth=0)
        style.map('TCombobox', fieldbackground=[('readonly', CARD)],
                  foreground=[('readonly', FG)], selectbackground=[('readonly', CARD)])
        style.configure('TProgressbar', background=ACCENT, troughcolor=CARD, borderwidth=0,
                        lightcolor=ACCENT, darkcolor=ACCENT)
        style.configure('Vertical.TScrollbar', background=CARD, troughcolor=PANEL,
                        arrowcolor=MUTED, bordercolor=PANEL, lightcolor=CARD, darkcolor=CARD)
        self.root.option_add('*TCombobox*Listbox.background', CARD)
        self.root.option_add('*TCombobox*Listbox.foreground', FG)
        self.root.option_add('*TCombobox*Listbox.selectBackground', '#2c5360')

    def text(self, parent, text='', size=11, color=FG, **kwargs):
        return tk.Label(parent, text=text, bg=parent.cget('bg'), fg=color,
                        font=('Segoe UI', size), anchor='w', justify='left', **kwargs)

    def button(self, parent, text, command, primary=False):
        return tk.Button(parent, text=text, command=command, bg=ACCENT if primary else CARD,
                         fg=BG if primary else FG, activebackground='#78ead0', activeforeground=BG,
                         relief='flat', bd=0, padx=14, pady=10, cursor='hand2', font=('Segoe UI', 10, 'bold'))

    def build(self):
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill='x', padx=26, pady=(20,18))
        self.text(header, 'Распознавание жестов', 11, ACCENT).pack(anchor='w')
        self.text(header, 'Управляй движением руки', 25).pack(side='left', pady=(5,0))
        self.badge = self.text(header, '●  УПРАВЛЕНИЕ НА ПАУЗЕ', 10, ORANGE)
        self.badge.pack(side='right')

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill='both', expand=True, padx=22)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = tk.Frame(body, bg=PANEL, width=285)
        left.grid(row=0, column=0, sticky='nsew', padx=(0,12))
        left.pack_propagate(False)
        self.side_canvases = []
        content = self.scroll_panel(left)
        self.text(content, '01  ИСТОЧНИК ВИДЕО', 10, ACCENT).pack(anchor='w', pady=(0,14))
        self.source_kind = tk.StringVar()
        self.kind_box = ttk.Combobox(content, textvariable=self.source_kind, values=self.SOURCE_NAMES,
                                     state='readonly', width=25)
        self.kind_box.pack(fill='x')
        self.kind_box.bind('<<ComboboxSelected>>', lambda _: self.select_source())
        self.source_options = tk.Frame(content, bg=PANEL)
        self.source_options.pack(fill='x', pady=(10,0))
        self.mirror = tk.BooleanVar(value=True)
        tk.Checkbutton(content, text='Зеркальное изображение', variable=self.mirror,
                       bg=PANEL, fg=MUTED, selectcolor=CARD, activebackground=PANEL,
                       activeforeground=FG, command=self.settings_changed).pack(anchor='w', pady=(6,8))
        self.connect_button = self.button(content, 'Подключить источник', self.connect, True)
        self.connect_button.pack(fill='x')
        self.disconnect_button = self.button(content, 'Отключить', self.disconnect)
        self.disconnect_button.pack(fill='x', pady=(6,12))
        self.connection_status = self.text(content, 'Источник не подключён', 10, MUTED, wraplength=244)
        self.connection_status.pack(fill='x', pady=(0,12))
        self.phone_panel = tk.Frame(content, bg=PANEL)
        self.phone_panel.pack(fill='x')

        center = tk.Frame(body, bg=BG)
        center.grid(row=0, column=1, sticky='nsew')
        center.rowconfigure(0, weight=1)
        center.columnconfigure(0, weight=1)
        self.preview = tk.Label(center, width=1, height=1, bg='#070d17', fg=MUTED, text='Подключите источник видео\n\nВидео и точки кисти появятся здесь',
                                font=('Segoe UI', 14), compound='center')
        self.preview.grid(row=0, column=0, sticky='nsew')
        status = tk.Frame(center, bg=PANEL, padx=16, pady=14)
        status.grid(row=1, column=0, sticky='ew', pady=(10,0))
        self.gesture_text = self.text(status, 'Ожидание руки', 21)
        self.gesture_text.pack(anchor='w')
        self.hint = self.text(status, 'Удерживайте жест примерно полсекунды', 10, MUTED, wraplength=470)
        self.hint.pack(anchor='w', pady=(3,10))
        self.progress = ttk.Progressbar(status, maximum=1)
        self.progress.pack(fill='x')
        self.metrics = self.text(status, '— FPS   ·   Видео не подключено', 10, MUTED)
        self.metrics.pack(anchor='w', pady=(8,0))
        log_panel = tk.Frame(center, bg=PANEL, padx=16, pady=12)
        log_panel.grid(row=2, column=0, sticky='ew', pady=(10,0))
        self.text(log_panel, 'ПОСЛЕДНИЕ ДЕЙСТВИЯ', 9, MUTED).pack(anchor='w', pady=(0,5))
        self.log_box = tk.Text(log_panel, height=4, bg=PANEL, fg=FG, relief='flat', bd=0,
                               font=('Segoe UI', 10), state='disabled', wrap='word')
        self.log_box.pack(fill='x')

        right = tk.Frame(body, bg=PANEL, width=280)
        right.grid(row=0, column=2, sticky='nsew', padx=(12,0))
        right.pack_propagate(False)
        inner = self.scroll_panel(right)
        self.text(inner, '02  ДЕЙСТВИЯ', 10, ACCENT).pack(anchor='w', pady=(0,14))
        self.profile = tk.StringVar(value='Рабочий стол')
        self.profile_box = ttk.Combobox(inner, values=list(PROFILES), textvariable=self.profile, state='readonly', width=24)
        self.profile_box.pack(fill='x')
        self.profile_box.bind('<<ComboboxSelected>>', lambda _: self.profile_changed())
        self.control_button = self.button(inner, 'Включить управление · F8', self.toggle_control, True)
        self.control_button.pack(fill='x', pady=(12,6))
        self.text(inner, 'F8 — включить / пауза даже при\nсвёрнутом окне. Esc — пауза в окне.', 9, MUTED).pack(anchor='w', pady=(0,12))
        self.mapping_panel = tk.Frame(inner, bg=PANEL)
        self.mapping_panel.pack(fill='x')
        self.mouse = tk.BooleanVar(value=False)
        tk.Checkbutton(inner, text='Управлять курсором', variable=self.mouse, bg=PANEL, fg=FG,
                       selectcolor=CARD, activebackground=PANEL, activeforeground=FG,
                       command=self.mouse_changed).pack(anchor='w', pady=(14,4))
        self.text(inner, 'Указательный палец — движение.\nЩипок после указания — щелчок.\nДержите ладонь лицом к камере.', 9, MUTED).pack(anchor='w')
        self.text(inner, 'Одна поза — одна команда.\nДля повтора уберите руку на 0,3 с.\nПри потере видео управление\nавтоматически встаёт на паузу.', 9, MUTED).pack(anchor='w', pady=(18,0))
        self.update_mappings()

        footer = tk.Frame(self.root, bg=BG)
        footer.pack(fill='x', padx=26, pady=14)
        self.text(footer, 'Локальная обработка  /  21 точка кисти  /  Без записи видео', 9, MUTED).pack(side='left')
        self.text(footer, 'Сначала подключите видео, затем включите управление', 9, ACCENT).pack(side='right')
        self.root.bind_all('<MouseWheel>', self.scroll_side)

    def scroll_panel(self, parent):
        canvas = tk.Canvas(parent, bg=PANEL, highlightthickness=0, width=1)
        scrollbar = ttk.Scrollbar(parent, orient='vertical', command=canvas.yview)
        scrollbar.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        canvas.configure(yscrollcommand=scrollbar.set)
        frame = tk.Frame(canvas, bg=PANEL, padx=14, pady=18)
        item = canvas.create_window((0,0), window=frame, anchor='nw')
        frame.bind('<Configure>', lambda _: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda event: canvas.itemconfigure(item, width=event.width))
        self.side_canvases.append(canvas)
        return frame

    def scroll_side(self, event):
        for canvas in self.side_canvases:
            if (canvas.winfo_rootx() <= event.x_root < canvas.winfo_rootx()+canvas.winfo_width()
                    and canvas.winfo_rooty() <= event.y_root < canvas.winfo_rooty()+canvas.winfo_height()):
                if canvas.bbox('all') and canvas.bbox('all')[3] > canvas.winfo_height():
                    canvas.yview_scroll(-int(event.delta/120), 'units')
                return

    def select_source(self):
        self.disconnect()
        for child in self.source_options.winfo_children():
            child.destroy()
        self.connect_button.configure(state='normal')
        kind = self.source_kind.get()
        if kind == self.PHONE:
            self.text(self.source_options, 'Телефон и компьютер — в одной\nWi-Fi сети или точке доступа.\nНажмите «Подключить источник».', 10, MUTED).pack(anchor='w')
        elif kind == self.WEBCAM:
            self.text(self.source_options, 'Камера', 10, MUTED).pack(anchor='w')
            self.camera_box = ttk.Combobox(self.source_options, state='readonly',
                                          postcommand=self.refresh_cameras, width=25)
            self.camera_box.pack(fill='x', pady=5)
            self.camera_box.bind('<<ComboboxSelected>>', lambda _: self.disconnect())
            self.refresh_cameras()
        else:
            self.text(self.source_options, 'Проверка на фотографиях.\nСистемные действия отключены.', 10, MUTED).pack(anchor='w')

    def refresh_cameras(self):
        row = self.camera_box.current()
        old = self.cameras[row] if row >= 0 else None
        try:
            cameras = enumerate_cameras(cv2.CAP_DSHOW)
        except Exception as exc:
            self.log('Ошибка поиска камер: '+str(exc))
            cameras = []
        self.cameras = cameras
        names, values = {}, []
        selected = None
        for i, cam in enumerate(cameras):
            name = cam.name or 'Веб-камера'
            names[name] = names.get(name, 0) + 1
            values.append(name if names[name] == 1 else f'{name} ({names[name]})')
            if old and (cam.path or cam.index) == (old.path or old.index):
                selected = i
            elif cam.index == self.initial_camera:
                selected = i
        if old and selected is None:
            self.disconnect()
        self.camera_box.configure(values=values)
        self.connect_button.configure(state='normal' if cameras else 'disabled')
        if cameras:
            self.camera_box.current(selected if selected is not None else 0)
        else:
            self.camera_box.set('Камеры не найдены')
        return old is None or selected is not None

    def settings_changed(self):
        self.disarm('Настройки видео изменены; включите управление снова')
        if self.worker:
            self.worker.mirror = self.mirror.get()

    def profile_changed(self):
        self.disarm('Профиль изменён; включите управление снова')
        self.controller.profile = self.profile.get()
        self.update_mappings()

    def update_mappings(self):
        for child in self.mapping_panel.winfo_children():
            child.destroy()
        for gesture, (description, _) in PROFILES[self.profile.get()].items():
            row = tk.Frame(self.mapping_panel, bg=CARD, padx=10, pady=8)
            row.pack(fill='x', pady=3)
            self.text(row, CONTROL_LABELS[gesture], 11, ACCENT).pack(anchor='w')
            self.text(row, description, 9, MUTED, wraplength=223).pack(anchor='w', pady=(2,0))

    def mouse_changed(self):
        self.disarm('Режим курсора изменён; включите управление снова')
        self.controller.mouse_enabled = self.mouse.get()

    def log(self, message):
        self.log_box.configure(state='normal')
        self.log_box.insert('1.0', time.strftime('%H:%M:%S')+'  '+message+'\n')
        self.log_box.delete('31.0', 'end')
        self.log_box.configure(state='disabled')

    def disarm(self, message=None):
        was_enabled = self.controller.enabled
        self.controller.pause()
        self.gate.reset()
        if hasattr(self, 'badge'):
            self.badge.configure(text='●  УПРАВЛЕНИЕ НА ПАУЗЕ', fg=ORANGE)
            self.control_button.configure(text='Включить управление · F8', bg=ACCENT, fg=BG)
        if was_enabled and message:
            self.log(message)

    def on_escape(self, event=None):
        # Alt+Esc / Esc sent by our gesture must not invoke the local pause binding.
        if time.monotonic()-getattr(self.controller.adapter, 'last_input_at', -float('inf')) < .25:
            return 'break'
        self.disarm('Управление поставлено на паузу')
        return 'break'

    def toggle_control(self):
        if self.controller.enabled:
            self.disarm('Пауза управления')
            return
        if self.demo:
            self.log('В демонстрации команды только отображаются')
            return
        if not self.controller.adapter.supported:
            self.log('Системное управление доступно в Windows')
            return
        if not self.worker or time.monotonic()-self.last_capture > 1.:
            self.log('Сначала дождитесь живого видео')
            return
        self.gate.reset()
        self.controller.reset_pointer()
        self.controller.enabled = True
        self.badge.configure(text='●  УПРАВЛЕНИЕ АКТИВНО · F8 ПАУЗА', fg=ACCENT)
        self.control_button.configure(text='Поставить на паузу · F8', bg=ORANGE, fg=BG)
        self.log('Управление включено · '+self.profile.get())

    def connect(self):
        self.disconnect()
        kind = self.source_kind.get()
        self.demo = kind == self.DEMO
        source = None
        try:
            if kind == self.PHONE:
                self.phone = PhoneCamera()
                self.addresses = self.phone.start()
                source = self.phone
                self.build_pairing()
                self.connection_status.configure(text='Ожидание телефона…\nОткройте QR-код камерой телефона.', fg=ORANGE)
            elif kind == self.WEBCAM:
                requested, self.initial_camera = self.initial_camera, None
                if not self.refresh_cameras() or not self.cameras:
                    raise RuntimeError('Камера недоступна. Откройте список камер.')
                cam = self.cameras[self.camera_box.current()]
                if requested is not None and cam.index != requested:
                    raise RuntimeError('Запрошенная камера не найдена. Выберите камеру.')
                source = Webcam(cam.index)
                self.connection_status.configure(text='Подключение веб-камеры…', fg=ORANGE)
            else:
                self.connection_status.configure(text='Демонстрация · без управления ОС', fg=ACCENT)
            self.worker = Worker(source, self.demo, self.mirror.get())
            self.log('Источник подключается · '+kind)
        except Exception as exc:
            self.disconnect()
            self.connection_status.configure(text=str(exc), fg=ORANGE)
            self.log('Ошибка подключения: '+str(exc))

    def build_pairing(self):
        self.text(self.phone_panel, 'СКАНИРУЙТЕ QR-КОД', 10, ACCENT).pack(anchor='w', pady=(0,6))
        self.text(self.phone_panel, 'Основная локальная сеть', 9, MUTED).pack(anchor='w', pady=(0,4))
        self.address_choice = tk.StringVar(value=self.addresses[0])
        self.text(self.phone_panel, urlsplit(self.address_choice.get()).netloc,
                  11, ACCENT).pack(anchor='w', pady=(0,8))
        self.qr_label = tk.Label(self.phone_panel, bg=PANEL)
        self.qr_label.pack()
        self.draw_qr()
        self.button(self.phone_panel, 'Скопировать ссылку', self.copy_url).pack(fill='x', pady=(8,0))
        self.text(self.phone_panel, 'Телефон и компьютер должны быть\nподключены к одной локальной сети.\n\n1. Откройте ссылку в браузере.\n2. Подтвердите локальный HTTPS-\nсертификат («Дополнительно»).\n3. Разрешите камеру и включите её.\n\nЕсли сеть компьютера изменилась,\nнажмите «Подключить источник»\nи сканируйте новый QR-код.\nПодробности — в README.', 9, MUTED).pack(anchor='w', pady=8)

    def draw_qr(self):
        qr = qrcode.make(self.address_choice.get()).get_image().convert('RGB')
        self.qr_image = ImageTk.PhotoImage(qr.resize((210,210), Image.Resampling.NEAREST))
        self.qr_label.configure(image=self.qr_image)

    def copy_url(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.address_choice.get())
        self.log('Ссылка телефона скопирована')

    def disconnect(self):
        self.disarm('Источник отключён')
        if self.worker:
            self.worker.close()
            self.worker = None
        if self.phone:
            phone, self.phone = self.phone, None
            phone.close()
        self.last_capture = self.last_packet = 0.
        self.fps = 0.
        self.demo = False
        if hasattr(self, 'phone_panel'):
            for child in self.phone_panel.winfo_children():
                child.destroy()
            self.connection_status.configure(text='Источник не подключён', fg=MUTED)
            self.gesture_text.configure(text='Ожидание руки')
            self.hint.configure(text='Удерживайте жест примерно полсекунды')
            self.metrics.configure(text='— FPS   ·   Видео не подключено')
            self.progress['value'] = 0
            self.preview.configure(image='', text='Подключите источник видео\n\nВидео и точки кисти появятся здесь')
            self.frame_image = None

    def show_frame(self, frame, points):
        image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        if points is not None:
            draw = ImageDraw.Draw(image)
            for chain in CHAINS:
                draw.line([tuple(points[i]) for i in chain], fill=ACCENT, width=3)
            for x, y in points:
                draw.ellipse((x-4,y-4,x+4,y+4), fill=ORANGE)
        width, height = max(100, self.preview.winfo_width()), max(100, self.preview.winfo_height())
        image.thumbnail((width, height), Image.Resampling.LANCZOS)
        canvas = Image.new('RGB', (width, height), '#070d17')
        canvas.paste(image, ((width-image.width)//2, (height-image.height)//2))
        self.frame_image = ImageTk.PhotoImage(canvas)
        self.preview.configure(image=self.frame_image, text='')

    def tick(self):
        if self.closing:
            return
        try:
            self.tick_once()
        except Exception as exc:
            self.disarm()
            self.log('Обработка восстановлена после ошибки: '+str(exc))
        finally:
            if not self.closing:
                self.tick_id = self.root.after(25, self.tick)

    def tick_once(self):
        now = time.monotonic()
        down = self.controller.adapter.f8_down()
        if down and not self.f8_was_down:
            self.toggle_control()
        self.f8_was_down = down
        if self.worker:
            if self.worker.error:
                message = self.worker.error
                self.disconnect()
                self.connection_status.configure(text=message, fg=ORANGE)
                self.log('Ошибка: '+message)
            else:
                packet = self.worker.take()
                if packet:
                    frame, points, label, captured, processed = packet
                    if now-captured <= 1.:
                        if self.last_packet:
                            instant = 1/max(.001, processed-self.last_packet)
                            self.fps = instant if not self.fps else self.fps*.8+instant*.2
                        self.last_packet, self.last_capture = processed, captured
                        event = self.gate.update(label, now)
                        try:
                            self.controller.track(label, points, frame.shape, now)
                            if event:
                                if self.demo:
                                    desc = PROFILES[self.profile.get()].get(event)
                                    if desc:
                                        self.log('Демо: '+desc[0])
                                else:
                                    action = self.controller.trigger(event, now)
                                    if action:
                                        self.log(action)
                        except Exception as exc:
                            self.disarm()
                            self.log('Управление остановлено: '+str(exc))
                        self.gesture_text.configure(text=CONTROL_LABELS[label])
                        description = PROFILES[self.profile.get()].get(label)
                        hint = description[0] if description else 'Покажите один из жестов справа'
                        if label in ('point', 'pinch'):
                            hint = 'Указание → курсор, щипок → щелчок' if self.mouse.get() else 'Включите режим курсора справа'
                        elif self.controller.enabled and self.gate.active == label:
                            hint = 'Команда отправлена. Для повтора уберите руку на 0,3 с'
                        self.hint.configure(text=hint)
                        self.progress['value'] = self.gate.progress if label in self.gate.COMMANDS else 0
                        h, w = frame.shape[:2]
                        self.metrics.configure(text=f'{w} × {h}   ·   {self.fps:.0f} FPS   ·   Задержка {(now-captured)*1000:.0f} мс   ·   '+('Демо' if self.demo else 'Живое видео'))
                        self.show_frame(frame, points)
                        self.connection_status.configure(text='Демонстрация · команды показаны в журнале' if self.demo else '● Видео подключено', fg=ACCENT)
                if self.last_capture and now-self.last_capture > 1.2:
                    if self.controller.enabled:
                        self.disarm('Видео потеряно — управление на паузе')
                    self.gesture_text.configure(text='Ожидание видео')
                    self.progress['value'] = 0
                    self.connection_status.configure(text='Нет свежих кадров. Проверьте подключение. После восстановления включите управление снова.', fg=ORANGE)
                    self.metrics.configure(text='0 FPS   ·   Поток прерван')

    def close(self):
        if self.closing:
            return
        self.closing = True
        try:
            if self.tick_id is not None:
                self.root.after_cancel(self.tick_id)
            self.disconnect()
        finally:
            self.controller.pause()
            self.root.destroy()


def launch(**kwargs):
    root = tk.Tk()
    app = App(root, **kwargs)
    try:
        root.mainloop()
    finally:
        app.controller.pause()
