from dataclasses import dataclass

import PIL.Image
import slint, asyncio, sys, subprocess, sounddevice, aiosqlite, json, os, numpy, PIL, io, traceback
from pathlib import Path



@dataclass
class NowPlaying:
    path: str | None = None
    duration: float = 0.0
    position: float = 0.0
    pause = False



class Player:
    def __init__(self, ffmpeg_path : Path, Window):
        self.__Window = Window
        self.ffmpeg = ffmpeg_path / 'ffmpeg.exe'
        self.ffprode = ffmpeg_path / "ffprobe.exe"
        self.is_playing = None
        self.slider_is_changing = False
        self.volume = 1.0
        asyncio.create_task(self.__player_update())



    async def play(self, path : str | Path = None):
        if path is not None:
            if type(path) is not str:
                path = str(path)

            self.is_playing = NowPlaying()
            self.is_playing.path = path
            await self.__set_attr()
            self.__Window.is_playing = True

            await asyncio.to_thread(self.__play_loop, path)


    async def seek(self, seconds : float):
        tasks = asyncio.all_tasks().copy()
        self.is_playing.pause = True
        while tasks == asyncio.all_tasks() and self.__current_process:
            await asyncio.sleep(0.1)
        else:
            await asyncio.to_thread(self.__play_loop, self.is_playing.path, seconds)
            

    def __play_loop(self, path : str, seek : int = 0):
        self.is_playing.pause = False
        sample_rate = 44100
        channels = 2
        chunk = 4096
        total_bytes = 0

        command = [
            str(self.ffmpeg),
            "-ss", str(seek),
            "-i", path,
            "-f", "s16le",
            "-acodec", "pcm_s16le",
            "-ar", str(sample_rate),
            "-ac", str(channels),
            "-"
        ]
        self.__current_process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        with sounddevice.RawOutputStream(samplerate=sample_rate, channels=channels, dtype='int16') as stream:
            while self.is_playing and not self.is_playing.pause:
                data = self.__current_process.stdout.read(chunk)
                
                if not data: # Трек закончился
                    break

                if self.is_playing and not self.is_playing.pause:
                    if self.volume != 1.0:
                        # 1. Читаем байты как int16
                        audio_data = numpy.frombuffer(data, dtype=numpy.int16)
                        # 2. Умножаем на громкость (во float32, чтобы избежать переполнения)
                        # и обрезаем значения в пределах допустимых для int16 (-32768 ... 32767)
                        adjusted_data = numpy.clip(audio_data * self.volume, -32768, 32767).astype(numpy.int16)
                        # 3. Переводим обратно в байты для RawOutputStream
                        data = adjusted_data.tobytes()
                    # --- КОНЕЦ БЛОКА РЕГУЛИРОВКИ ГРОМКОСТИ ---

                    stream.write(data)
                    total_bytes += chunk
                    self.is_playing.position = seek + (total_bytes / (sample_rate * channels * 2))
                        
        stream.close()
        self.__cleanup()


    async def __player_update(self):
        while True:
            if self.is_playing:
                if not self.slider_is_changing:
                    self.__Window.playhead_seconds = self.is_playing.position
                self.__Window.playhead_label = f"{int(self.is_playing.position)//60}:{int(self.is_playing.position % 60):02d}"
            else:
                self.__Window.playhead_seconds = 0
                self.__Window.duration_seconds = 0
                self.__Window.is_playing = False
                self.__Window.playhead_label = "0:00"
            await asyncio.sleep(1)


    def __cleanup(self):
        if self.__current_process:
            try:
                self.__current_process.kill()
            except (subprocess.TimeoutExpired, ProcessLookupError):
                pass
            self.__current_process = None


    async def __set_attr(self):
        def get_attr():
            cmd = [
                str(self.ffprode),
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                self.is_playing.path,
            ]

            result = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            return json.loads(result.stdout.read())

        def get_cover():
            cmd = [
                str(self.ffmpeg),
                "-v", "quiet",
                "-i", self.is_playing.path,
                "-an",
                "-c:v", "copy",
                "-f", "image2", "pipe:1"
            ]
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
                raw_bytes, _ = proc.communicate()

            if not raw_bytes:
                return None

            pil_img = PIL.Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
            pic_array = numpy.array(pil_img, dtype=numpy.uint8)
            return numpy.ascontiguousarray(pic_array, dtype=numpy.uint8)

        attr = await asyncio.to_thread(get_attr)
        cover = await asyncio.to_thread(get_cover)
        #print(json.dumps(attr, indent=4, ensure_ascii=False))
        if cover is not None:
            self.__Window.current_track_cover = slint.Image.load_from_array(cover)
        else:
            self.__Window.current_track_cover = slint.Image()
        self.is_playing.duration = float(attr["format"]["duration"])

        format_tags = attr.get("format", {}).get("tags", {})
        stream_tags = (attr.get("streams") or [{}])[0].get("tags", {})
        tags = {k.lower(): v for k, v in {**format_tags, **stream_tags}.items()}

        self.__Window.current_track_title = tags.get("title", Path(self.is_playing.path).stem)
        self.__Window.current_track_artist = tags.get("artist", "")
        self.__Window.duration_seconds = self.is_playing.duration
        self.__Window.duration_label = f"{int(self.is_playing.duration)//60}:{int(self.is_playing.duration % 60):02d}"


    def stop(self):
        self.is_playing = None



class App:
    def __init__(self):
        if sys.platform == "win32":
            from windows.windowshandler import WindowsHander
            self.handler = WindowsHander()
        elif sys.platform == "linux":
            pass
        else:
            os._exit(0)
        self.ui = slint.load_file("assets/ui.slint")
        self.Window = self.ui.MainWindow()
        self.Window.seek_requested = self.seek_requested
        self.Window.seek_preview = self.seek_preview
        self.Window.play_pause_requested = self.play_pause_requested
        self.Window.volume_changed = self.volume_changed
        self.handler.Window = self.Window
        


    def play_pause_requested(self):
        if self.player.is_playing.pause:
            self.player.is_playing.pause = False
            self.Window.is_playing = True
            asyncio.create_task(self.player.seek(self.player.is_playing.position))
        else:
            self.player.is_playing.pause = True
            self.Window.is_playing = False

    def seek_requested(self, value):
        self.player.slider_is_changing = False
        asyncio.create_task(self.player.seek(value))

    def seek_preview(self, value):
        self.player.slider_is_changing = True

    def volume_changed(self, value):
        self.player.volume = value


    async def SetUp(self):
        self._db = await aiosqlite.connect("data.db")

        await self._db.execute("""
            CREATE TABLE IF NOT EXISTS songs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                artist TEXT DEFAULT 'Unknown Artist',
                album TEXT DEFAULT 'Unknown Album',
                genre TEXT,
                duration INTEGER NOT NULL,          -- Длительность в секундах
                file_path TEXT NOT NULL UNIQUE,     -- Путь к файлу или URL (уникальный)
                cover BLOB,
                is_favorite INTEGER DEFAULT 0,      -- 1 = в избранном, 0 = нет
                play_count INTEGER DEFAULT 0,
                last_played DATETIME,
                added_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await self._db.execute("CREATE INDEX IF NOT EXISTS idx_songs_search ON songs(title, artist)")
        await self._db.execute("""
            CREATE TABLE IF NOT EXISTS playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT,
                cover BLOB,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await self._db.execute("""
            CREATE TABLE IF NOT EXISTS playlist_songs (
                playlist_id INTEGER NOT NULL,
                song_id INTEGER NOT NULL,
                position INTEGER NOT NULL, -- Порядок песни в плейлисте
                added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (playlist_id, song_id),
                FOREIGN KEY (playlist_id) REFERENCES playlists(id) ON DELETE CASCADE,
                FOREIGN KEY (song_id) REFERENCES songs(id) ON DELETE CASCADE
            )
        """)
        await self._db.execute("CREATE INDEX IF NOT EXISTS idx_playlist_songs_pid ON playlist_songs(playlist_id)")
        await self._db.commit()
        
        await self.handler.centred()
        await self.handler.init_env(self.quit)
        self.player = Player(self.handler.ffmpeg_path, self.Window)
        await self.test_func()
        return self.Window


    async def test_func(self):
        #self.Window.current_track_title = "test"
        asyncio.create_task(self.player.play(Path("test.mp3")))
        await asyncio.sleep(15)
        print("stop")
        #self.player.stop()


    def quit(self):
        self.player.stop()
        slint.quit_event_loop()



if __name__ == "__main__":
    app = App()

    try:
        slint.run_event_loop(app.SetUp())
    except KeyboardInterrupt:
        pass
    finally:
        os._exit(0)