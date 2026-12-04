import os
from pathlib import Path
import logging
logger = logging.getLogger(__name__)
import numpy as np
from typing import Any, Dict, Iterable, Optional, Protocol, runtime_checkable, Tuple, List, Union
import sys
import time

# Setup multiprocessing with 'spawn' method
import multiprocessing as mp
import queue
from multiprocessing import shared_memory
mp.set_start_method("spawn", force=True)

# How long finalize() waits for a writer process to attach to its shared memory. Starting a
# spawned process (importing zarr etc.) takes seconds; a stack shorter than that, or one
# stopped right after it was prepared, finalizes before the child has attached.
ATTACH_TIMEOUT_S = 120.0
# How long write_frame() waits for a free place in the shared buffer before it looks
# whether the writer process is still running. Waiting itself is normal: it is how a slow
# disk slows the camera down instead of losing frames.
WRITER_CHECK_S = 1.0


def wait_for_writer_attach(proc, attached, timeout=ATTACH_TIMEOUT_S, poll=0.05) -> bool:
    """Wait until the writer process has attached to the shared memory.

    On Windows a shared-memory block is deleted when its last handle closes, so the parent
    must keep its handle open until the child has opened its own. Returns True once
    `attached` is set; False if the process exited first or the timeout ran out.
    """
    deadline = time.monotonic() + timeout
    while not attached.wait(poll):
        if proc is not None and not proc.is_alive():
            return attached.is_set()
        if time.monotonic() > deadline:
            return False
    return True


from mesoSPIM.src.plugins.ImageWriterApi import (
    ImageWriter, WriterCapabilities, WriteRequest, API_VERSION, FileNaming, WriteImage, FinalizeImage
)

# Install zarr via pip if needed
from mesoSPIM.src.plugins.utils import install_and_import
from mesoSPIM.src.utils.acquisitions import without_time_index
install_and_import('zarr', version='3.1.3')
import zarr


# For loose plugin imports, ensure mesospim-plugins is in sys.path
root = Path(__file__).resolve().parents[2]  # points at mesospim-plugins/mesospim-plugins
print(f'{root=}')
if str(root) not in sys.path:
    sys.path.append(str(root))

# Plugin specific imports
from plugins.support_files.ImageWriters.OmeZarrWriterMP.omezarr_writer import (
    PyramidSpec, ChunkScheme,
    Live3DPyramidWriter, plan_levels,
    compute_xy_only_levels, FlushPad,
    BloscCodec, BloscShuffle,
    XmlWriter, omezarr_writer_worker, channel_colour, ZARR_TEMP_SUFFIX_LEN
)


class OMEZarrWriterMP(ImageWriter):
    '''
    A Multiprocess OME-Zarr Image Writer Plugin for mesoSPIM
    MP is used to offload the writing of data to disk to a separate process
    to prevent bottlenecks during acquisition.

    Write Tiles as OME-Zarr
    Each tile is written into a different folder inside a larger .ome.zarr folder.
    This writer also produces a BigStitcher XML file (any ome_version) for easy import into BigStitcher


    OME.ZARR parameters
    This ImageWriter generates ome.zarr specification multiscale data on the fly during acquisition.
    The default parameter should work pretty well for most setups with little to no performance degradation
    during acquisition. Defaults include compression which will save disk space and can also improve
    performance because less data is written to disk. Data are written into shards which limits the number of
    files generated on disk.

    Chunks can be set to adjust with each multiscale. Base and target chunks are defined and will start
    with the base shape and automatically shift towards target with each scale. Chunks have a big influence on IO.
    Bigger chunks means less and more efficient IO, very small chunks will degrade performance on some hardware.
    Test on your hardware.

    ome_version: default: "0.5". Selects whether to write ome-zarr v0.5 (zarr v3 and support for sharding) or
    v0.4 (zarr v2 and NO support for sharding). If "0.4" is selected, the 'shards' option is ignored.

    compression: default: zstd-5. This is a good trade off of compute and compression. In our tests, there is
    little to no performance degradation when using this setting.

    generate_multiscales: default: True. True will generate ome-zarr specification multiscale during acquisition.
    False will only save the original resolution data.

    shards are defined by default. Be careful, shard shape must be defined carefully to prevent performance
    degradation. We suggest that shards are shallow in Z and as large as you camera sensor in XY.
    For best performance set the base and target chunks to the same z-depth as your shards.


    OPTIONAL: Place the following entry into the mesoSPIM configuration file and change as needed

    MP_OME_Zarr_Writer = {
        'ome_version': '0.5', # 0.4 (zarr v2), 0.5 (zarr v3, sharding supported)
        'generate_multiscales': True, #True, False. False: only the primary data is saved. True: multiscale data is generated
        'compression': 'zstd', # None, 'zstd', 'lz4'
        'compression_level': 5, # 1-9
        'shards': (64,6000,6000), # None or Tuple specifying max shard size. (axes: z,y,x), ignored if ome_version "0.4"
        'base_chunks': (64,256,256), # Tuple specifying starting chunk size (multiscale level 0). Bigger chunks, less files (axes: z,y,x)
        'target_chunks': (64,64,64), # Tuple specifying ending chunk size (multiscale highest level). Bigger chunks, less files (axes: z,y,x)

        # BigStitcher Specific Options
        'write_big_stitcher_xml': True, # True, False
        'flip_xyz': (True, True, False), # match BigStitcher coordinates to mesoSPIM axes.
        'transpose_xy': False, # in case X and Y axes need to be swapped for the correct BigStitcher tile positions

        # Multiprocess options
        'ring_buffer_size': 512, # The number of frames buffered into shared memory for the MP writer.

        # Cache location
        # Location where tile data is written and then moved to defined acquisition directory
        # Each tile is acquired and then data are moved to the acquisition directory before the process is closed.
        # Suggest a fast NVME before moving to HDD or network-attached storage.
        # This can add stability to the acquisition for network acquisitions
        'write_cache': None,
        }
        '''

    def __init__(self):
        super().__init__()
        self.omezarr_writer = None  # not used in process mode, but keep for API compatibility
        self._shm = None
        self._ring = None
        self._ring_size = None
        self._frame_shape = None
        self._work_q = None
        self._free_q = None
        self._writer_proc = None
        self._writer_attached = None
        # The writer process that was found dead while its stack was still being acquired.
        self._lost_proc = None
        self.xml_writer = None
        self.req = None
        self._background_writers: list[tuple[mp.Process, str]] = []

    writer = None
    write_request = None

    @classmethod
    def api_version(cls) -> str:
        return API_VERSION

    @classmethod
    def name(cls) -> str:
        return 'MP_OME_Zarr_Writer'

    @classmethod
    def capabilities(cls):
        return WriterCapabilities(
            dtype=["uint16"],
            ndim=[2, 3],
            supports_chunks=True,
            supports_compression=True,
            supports_multiscale=True,
            supports_overwrite=False,
            streaming_safe=True,
        )
    @classmethod
    def file_extensions(cls) -> Union[None, str, list[str]]:
        return ['.ome.zarr']

    @classmethod
    def file_names(cls):
        return FileNaming(
            # Passed to filename_wizard for selection of file formats in UI
            FormatSelectionOption = 'MP OME Zarr: ~.ome.zarr', # Selection Box Test when selecting file format
            WindowTitle = "Autogenerate OME Zarr File Names",
            WindowSubTitle = "Files are saved in OME Zarr '.ome.zarr' format",
            WindowDescription = cls.name(), # Unique description to register with ui
            IncludeMag = True,
            IncludeTile = False,
            IncludeChannel = True,
            IncludeFilter = False,
            IncludeShutter = False,
            IncludeRotation = False,
            IncludeSuffix = None,      # Str suffix to be appended to the end of filenames
            SingleFileFormat = True,  # Will all tiles be written into 1 file (.h5 for example)
            IncludeAllChannelsInSingleFileFormat = True,  # Will put all channels in name if SingleFileFormat==True
        )

    # Example frame shape
    Y, X = 2048, 2048
    RING_SIZE = 16  # number of frames that can be queued at once

    def _create_shared_ringbuffer(self, ring_buffer_size: int, Y: int, X: int) -> None:
        """
        Create a shared memory ring buffer to hold image frames.
        Stores SharedMemory object and numpy view on self.
        """
        nbytes = ring_buffer_size * Y * X * np.dtype('uint16').itemsize
        shm = shared_memory.SharedMemory(create=True, size=nbytes)
        buf = np.ndarray((ring_buffer_size, X, Y), dtype=np.uint16, buffer=shm.buf)

        self._shm = shm
        self._ring = buf
        self._ring_size = ring_buffer_size
        self._frame_shape = (X, Y)

    @classmethod
    def wizard_parameters(cls):
        '''The tunable OME-Zarr settings: the defaults used by open(), and the rows
        the filename wizard shows so they can be changed for one acquisition.

        {key: (default, help text)}. Values set here or in the config file win over
        the defaults; the config entry is the dict named cls.name().
        '''
        return {
            'ome_version': ('0.5', "'0.4' = zarr v2, no sharding. '0.5' = zarr v3, sharding supported"),
            'generate_multiscales': (True, 'False saves only the full-resolution data'),
            'compression': ('zstd', "None, 'zstd' or 'lz4'. zstd-5 costs almost no speed and saves disk"),
            'compression_level': (5, '1-9'),
            'shards': ((64, 6000, 6000), 'Max shard size (z,y,x), or None. Shallow in z, sensor-sized in xy. Ignored for ome_version 0.4'),
            'base_chunks': ((64, 256, 256), 'Chunk size (z,y,x) at multiscale level 0. Bigger chunks = fewer files and better IO'),
            'target_chunks': ((64, 64, 64), 'Chunk size (z,y,x) at the smallest multiscale level'),
            'write_big_stitcher_xml': (True, 'BigStitcher XML for drag-and-drop import'),
            'flip_xyz': ((False, False, False), 'Match BigStitcher coordinates to the mesoSPIM axes'),
            'transpose_xy': (False, 'Swap x and y for correct BigStitcher tile positions'),
            'ring_buffer_size': (512, 'Frames buffered in shared memory for the writer process'),
            'write_cache': (None, 'Scratch directory (a fast NVMe) the tile is written to before being moved to the acquisition folder, or None'),
        }

    @staticmethod
    def group_name(acq, acq_list) -> str:
        '''Descriptive name of the per-tile .ome.zarr group written inside the acquisition file.'''
        mag = acq['zoom'].removesuffix('x')  # '2x' -> '2'; '20x_custom(t25)' stays whole
        laser = acq['laser'].removesuffix('nm').strip().replace(' ', '_')  # '488 nm', '488nm' -> '488'
        rot = acq['rot']
        shutter_id = 0 if acq['shutterconfig'] == 'Left' else 1
        tile = acq_list.get_tile_index(acq)
        filter = acq['filter'].replace(' ', '_').replace('/', '_')  # clean up filter name for filename
        return f'Mag{mag}_Tile{tile}_Ch{laser}_Flt{filter}_Sh{shutter_id}_Rot{rot}.ome.zarr'

    # Longest key zarr writes inside a tile group: '/<level>/c/<z>/<y>/<x>' (zarr v3 chunk/shard
    # keys; v2 keys and the zarr.json/.zarray files are shorter).
    # ponytail: fixed digit budget, holds for <100 levels, <100000 z-chunks, <1000 xy-chunks.
    _LONGEST_ZARR_KEY = len('/99/c/99999/999/999')

    @classmethod
    def longest_write_paths(cls, uri: str, acq, acq_list, writer_config=None) -> list[tuple[str, int]]:
        '''Where this writer puts files for one acquisition, and the length of the longest file path
        it creates there: [(folder, longest path length)]. Used by the pre-flight check against
        the Windows path limits. `uri` is the acquisition file path, as passed in WriteRequest.'''
        p = {key: default for key, (default, _help) in cls.wizard_parameters().items()}
        p.update(writer_config or {})
        group = cls.group_name(acq, acq_list)
        tail = cls._LONGEST_ZARR_KEY + ZARR_TEMP_SUFFIX_LEN
        group_path = os.path.join(uri, group)
        paths = [(group_path, len(group_path) + tail)]
        if p['write_cache']:
            # omezarr_writer_worker writes to <write_cache>/<YYYYmmdd_HHMMSS>_<group>.<12 hex> first
            cache_path = os.path.join(os.path.realpath(p['write_cache']), f'{"0" * 15}_{group}.{"0" * 12}')
            paths.append((cache_path, len(cache_path) + tail))
        return paths

    def open(self, req: WriteRequest) -> None:
        assert self.compatible_suffix(req), f'URI suffix not compatible with {self.name()}'
        assert req.origin_um is not None, 'the request does not say where the stack lies (origin_um)'

        #############################################################
        ####  Defaults, overridden by the config file / wizard  ###
        #############################################################
        p = {key: default for key, (default, _help) in self.wizard_parameters().items()}
        p.update(req.writer_config_file_values or {})
        ome_version = p['ome_version']
        generate_multiscales = p['generate_multiscales']
        compression = p['compression']
        compression_level = p['compression_level']
        shards = p['shards']
        base_chunks = p['base_chunks']
        target_chunks = p['target_chunks']
        write_big_stitcher_xml = p['write_big_stitcher_xml']
        flip_xyz = p['flip_xyz']
        transpose_xy = p['transpose_xy']
        ring_buffer_size = p['ring_buffer_size']
        write_cache = p['write_cache']

        # Save req so metadata_file_info can see it
        self.req = req
        acq = req.acq
        acq_list = req.acq_list

        # Logic for naming files and metadata
        self.omezarr_group_name = self.group_name(acq, acq_list)

        self.current_acquire_file_path = req.uri + '/' + self.omezarr_group_name

        self.big_stitcher_xml_filename = str(req.uri) + '.xml'

        # create writer object if the view is first in the list
        if acq == acq_list[0]:

            zarr_version = 2 if ome_version == "0.4" else 3
            zarr.open_group(req.uri, mode="a", zarr_version=zarr_version)

            if write_big_stitcher_xml:
                # the BigStitcher XML overhead
                self.xml_writer = XmlWriter(self.big_stitcher_xml_filename,
                                            nsetups=len(acq_list),
                                            nilluminations=req.num_shutters,
                                            nchannels=req.num_channels,
                                            nangles=req.num_rotations,
                                            ntiles=req.num_tiles,
                                            ntimes=1,
                                            zarr_version=zarr_version)
            else:
                self.xml_writer = None

        px_size_zyx = (req.z_res, req.y_res, req.x_res)

        if self.xml_writer:
            sign_xyz = (1 - np.array(flip_xyz)) * 2 - 1

            if transpose_xy:
                tile_translation = (sign_xyz[1] * acq['y_pos'] / px_size_zyx[1],
                                    sign_xyz[0] * acq['x_pos'] / px_size_zyx[2],
                                    sign_xyz[2] * acq['z_start'] / px_size_zyx[0])
            else:
                tile_translation = (sign_xyz[0] * acq['x_pos'] / px_size_zyx[2],
                                    sign_xyz[1] * acq['y_pos'] / px_size_zyx[1],
                                    sign_xyz[2] * acq['z_start'] / px_size_zyx[0])

            affine_matrix = np.array(((1.0, 0.0, 0.0, tile_translation[0]),
                                      (0.0, 1.0, 0.0, tile_translation[1]),
                                      (0.0, 0.0, 1.0, tile_translation[2])))



            self.xml_writer.append_acquisition(iacq=acq_list.index(acq),
                                               group_name=self.omezarr_group_name,
                                               illumination=acq_list.find_value_index(acq['shutterconfig'],
                                                                                      'shutterconfig'),
                                               channel=acq_list.find_value_index(acq['laser'], 'laser'),
                                               angle=acq_list.find_value_index(acq['rot'], 'rot'),
                                               tile=acq_list.get_tile_index(acq),
                                               voxel_units='um',
                                               voxel_size_xyz=(px_size_zyx[2], px_size_zyx[1], px_size_zyx[0]),
                                               calibration=(1.0, 1.0, px_size_zyx[0] / px_size_zyx[2]),
                                               m_affine=affine_matrix,
                                               name_affine="Translation to Regular Grid",
                                               stack_shape_zyx=(req.shape[0], req.shape[2], req.shape[1])
                                               # x and y need to be exchanged to account for the image rotation
                                               )
        # ZARR Writer setup
        Z_EST, Y, X = (req.shape[0], req.shape[2], req.shape[1])

        xy_levels = compute_xy_only_levels(px_size_zyx)
        if generate_multiscales:
            # Smaller copies are made until the next one would be narrower than 16 pixels:
            # about 40 x 24 for a full camera frame. The smallest copy is what a viewer
            # loads to show many tiles at once, and the one this used to stop at (near
            # 158 x 93) is far more than a tile's few dozen screen pixels need.
            levels = plan_levels(Y, X, Z_EST, xy_levels, min_dim=16)
        else:
            levels = 1

        spec = PyramidSpec(
            z_size_estimate=Z_EST,  # big upper bound; we'll truncate at the end
            y=Y, x=X, levels=levels,
        )

        shard_shape = shards
        scheme = ChunkScheme(base=base_chunks, target=target_chunks)

        compressor = compression
        if compression:
            compressor = BloscCodec(cname=compression, clevel=compression_level, shuffle=BloscShuffle.bitshuffle)

        # Setup multiprocessing ring buffer
        # self.shared_memory
        # self.rig_buffer
        self._create_shared_ringbuffer(ring_buffer_size, req.shape[1], req.shape[2])
        shm_name = self._shm.name

        # --- Create queues ---
        ctx = mp.get_context("spawn")
        self._work_q = ctx.Queue(maxsize=ring_buffer_size)
        self._free_q = ctx.Queue(maxsize=ring_buffer_size)

        # Initialize free-slot queue with all indices
        for i in range(ring_buffer_size):
            self._free_q.put(i)

        laser = acq['laser'].removesuffix('nm').strip()  # the channel's name: '488 nm' -> '488'

        # --- Spawn writer process, which owns Live3DPyramidWriter ---
        writer_kwargs = dict(
            spec=spec,
            voxel_size=px_size_zyx,
            path=self.current_acquire_file_path,
            ingest_queue_size=256,
            max_workers=2,  # or 1 if you want the child single-threaded
            max_inflight_chunks=8,
            chunk_scheme=scheme,
            compressor=compressor,
            shard_shape=shard_shape,
            flush_pad=FlushPad.DUPLICATE_LAST,
            async_close=False, # Force sync close to ensure all data is written before proceeding, sync not compatible with Multiprocess
            translation=tuple(req.origin_um),
            ome_version=ome_version,
            # Each store holds one channel; its omero block says which one.
            channel_label=laser,
            channel_color=channel_colour(laser),
        )

        self._writer_attached = ctx.Event()
        self._writer_proc = ctx.Process(
            target=omezarr_writer_worker,  # From omezarr_writer.py
            args=(
                shm_name,
                (Y, X),
                ring_buffer_size,
                writer_kwargs,
                self._work_q,
                self._free_q,
                write_cache,
                self._writer_attached,
            ),
            daemon=True,
        )

        self._writer_proc.start()

        # remember this writer as “in the background”
        self._background_writers.append((self._writer_proc, shm_name))
        logger.debug("Added a new writer process to the list, total writer processes running: %d", len(self._background_writers))

        # You no longer instantiate Live3DPyramidWriter here in the parent.
        self.omezarr_writer = None  # keep attribute for compatibility

        self.metadata_file_info()

    # Width of the column bands used by _copy_into_slot(). 256 measured fastest on the
    # 5056x2960 frame; 64-512 are all within ~20%, so it needs no per-machine tuning.
    _COPY_BAND_COLS = 256

    @classmethod
    def _copy_into_slot(cls, dst: np.ndarray, frame: np.ndarray) -> None:
        """np.copyto(dst, frame), banded by columns when the source is strided. Bit-identical."""
        if frame.flags['C_CONTIGUOUS']:
            np.copyto(dst, frame)
            return
        ncols = dst.shape[-1]
        for i in range(0, ncols, cls._COPY_BAND_COLS):
            j = min(i + cls._COPY_BAND_COLS, ncols)
            np.copyto(dst[..., i:j], frame[..., i:j])

    def write_frame(self, data: WriteImage):
        frame = data.image

        # Basic sanity checks
        assert frame.dtype == np.uint16
        assert frame.shape == self._frame_shape, (
            f"Expected frame shape {self._frame_shape}, got {frame.shape}"
        )

        total_start = time.perf_counter()

        # Get a free slot (blocks if all slots are in use -> back-pressure)
        t0 = time.perf_counter()
        slot = self._free_slot()
        if slot is None:
            return  # the writer process has died: this stack cannot be written any more
        wait_ms = (time.perf_counter() - t0) * 1000

        # Copy the frame into shared memory. The caller passes image.T[::-1], a
        # non-contiguous view: a flat np.copyto() walks it with a full-row stride and
        # thrashes cache/TLB (~60 ms per 5056x2960 frame); 256-column bands copy the same
        # bytes in ~9 ms, which also frees the GIL for the camera thread.
        t0 = time.perf_counter()
        self._copy_into_slot(self._ring[slot], frame)
        copy_ms = (time.perf_counter() - t0) * 1000

        # Tell writer process which slot to read
        t0 = time.perf_counter()
        self._work_q.put(slot)
        put_ms = (time.perf_counter() - t0) * 1000

        total_ms = (time.perf_counter() - total_start) * 1000

        if total_ms > 20:
            logger.info(
                "MP handoff: total=%.1f ms "
                "free_slot_wait=%.1f ms "
                "copy=%.1f ms "
                "queue_put=%.1f ms "
                "C_contiguous=%s strides=%s",
                total_ms,
                wait_ms,
                copy_ms,
                put_ms,
                frame.flags['C_CONTIGUOUS'],
                frame.strides
            )

    @property
    def failure(self) -> Optional[str]:
        """What to tell the operator while the stack being acquired is not being written.

        None as long as all is well. It is a sentence once the writer process of this stack
        has died, and it is None again when the next stack starts with a new process.
        """
        if self._lost_proc is None or self._lost_proc is not self._writer_proc:
            return None
        return ("NOT SAVING: the file-writing process stopped unexpectedly, "
                "the rest of this stack is lost (see the log)")

    def _free_slot(self) -> Optional[int]:
        """A free place in the shared buffer, or None when the writer process has died.

        The writer process hands a place back once it has taken the frame out of it. When
        all places are taken the camera waits here, which is how a slow disk slows the
        acquisition down instead of losing frames. A writer process that has died (the
        disk is full, the folder has gone, it ran out of memory) never hands a place back.
        Waiting for it without end froze the acquisition, and the Stop button with it. So
        the wait is in steps, and between two steps the process is looked at. If it is
        gone, the rest of the stack is dropped and the log says so, once.
        """
        proc = self._writer_proc
        if self._lost_proc is not None and self._lost_proc is proc:
            return None
        while True:
            try:
                return self._free_q.get(timeout=WRITER_CHECK_S)
            except queue.Empty:
                if proc is None or proc.is_alive():
                    continue
            try:  # a place it gave back just before it ended
                return self._free_q.get_nowait()
            except queue.Empty:
                pass
            self._lost_proc = proc
            logger.error("OME-Zarr writer process (pid=%s) ended unexpectedly with exitcode=%s while its stack "
                         "was still being acquired. The frames from here on are dropped and %s is incomplete. "
                         "The terminal shows the error the process ended with.",
                         proc.pid, proc.exitcode, getattr(self, 'current_acquire_file_path', 'the stack'))
            return None

    def _ask_writer_to_finish(self) -> bool:
        """Tell this stack's writer process that no more frames are coming.

        Returns False when it could not be told because it has died. The queue has as many
        places as the shared buffer. A dead process leaves it full, and an ordinary put()
        would then wait forever, so this one also waits in steps and looks at the process.
        """
        work_q, proc = self._work_q, self._writer_proc
        if work_q is None:
            return False
        while True:
            try:
                work_q.put(None, timeout=WRITER_CHECK_S)
                return True
            except queue.Full:
                if proc is None or not proc.is_alive():
                    return False

    def finalize(self, finalize_image: FinalizeImage) -> None:

        logger.info("MP finalize: ENTER")
        # Tell this tile's writer process to finish
        if self._work_q is not None:
            try:
                logger.info("MP finalize: sending work_q sentinel")
                if self._ask_writer_to_finish():
                    logger.info("MP finalize: work_q sentinel sent")
                else:
                    logger.error("MP finalize: the writer process has ended already (exitcode=%s): %s is "
                                 "incomplete", getattr(self._writer_proc, 'exitcode', None),
                                 self.current_acquire_file_path)
            except Exception:
                logger.exception("Failed to send shutdown to writer process")

        # The child may still be starting (short stack, or Stop right after open()).
        # Closing our shm handle before it has attached deletes the block on Windows.
        proc, attached = self._writer_proc, self._writer_attached
        if proc is not None and attached is not None:
            if not attached.is_set():
                logger.info("MP finalize: waiting for the writer process to attach to shared memory")
            t0 = time.monotonic()
            if wait_for_writer_attach(proc, attached):
                logger.info("MP finalize: writer process attached (waited %.1f s)", time.monotonic() - t0)
            else:
                logger.error("OME-Zarr writer process did not attach to shared memory (alive=%s, exitcode=%s): "
                             "%s is likely incomplete", proc.is_alive(), proc.exitcode,
                             self.current_acquire_file_path)

        # DO NOT join here → let it run in the background
        # Just drop our references so they don't get reused accidentally
        self._writer_proc = None
        self._writer_attached = None
        self._work_q = None
        self._free_q = None

        # IMPORTANT: close our handle to the shm, but DO NOT unlink it
        if self._shm is not None:
            try:
                self._shm.close()
            except Exception:
                logger.exception("Error closing shared memory handle in finalize()")
            self._shm = None
            self._ring = None

        logger.info("MP finalize: parent shm closed")

        # BigStitcher XML logic still happens here, but:
        acq = finalize_image.acq
        acq_list = finalize_image.acq_list

        logger.info(
            "MP finalize: last_acq=%s xml_writer=%s background_writers=%d",
            acq == acq_list[-1],
            self.xml_writer is not None,
            len(self._background_writers),
        )

        if self.xml_writer and acq == acq_list[-1]:
            # Before writing XML or returning at the very end of the experiment,
            # wait for all background writers and clean up their shared memory.
            logger.info("MP finalize: waiting for background writers")
            self._wait_for_background_writers()
            logger.info("MP finalize: background writers FINISHED")

            self.xml_writer.set_attribute_labels('channel', tuple(acq_list.get_unique_attr_list('laser')))
            self.xml_writer.set_attribute_labels('illumination', tuple(acq_list.get_unique_attr_list('shutterconfig')))
            self.xml_writer.set_attribute_labels('angle', tuple(acq_list.get_unique_attr_list('rot')))
            self.xml_writer.write()

    def abort(self) -> None:
        proc, attached = self._writer_proc, self._writer_attached
        try:
            self._ask_writer_to_finish()
            if proc is not None:
                # As in finalize(): a process that is still starting has not opened the shared
                # memory yet. Taking the memory away under it makes it end with an error, and on
                # Windows the block is deleted the moment our handle is the last one to close.
                if attached is not None:
                    wait_for_writer_attach(proc, attached)
                proc.join(timeout=5.0)
        except Exception:
            logger.exception("Error while stopping the OME-Zarr writer process")
        finally:
            if self._shm is not None:
                self._shm.close()
                try:
                    self._shm.unlink()
                except FileNotFoundError:
                    pass
                self._shm = None
                self._ring = None

    @staticmethod
    def acquisition_stem(uri) -> str:
        '''The acquisition's name as the files beside the data begin with: without its
        '.ome.zarr' ending, and with a time lapse's mark after it, so that every time point
        keeps files of its own ('Sample.ome_Time003.zarr' -> 'Sample_Time003').'''
        name = Path(uri).name
        plain = without_time_index(name)
        if plain == name:
            return name.removesuffix('.ome.zarr')
        at = next((i for i, (a, b) in enumerate(zip(name, plain)) if a != b), len(plain))
        return plain.removesuffix('.ome.zarr') + name[at:at + len(name) - len(plain)]

    def metadata_file_info(self) -> str:
        """
        Return the file name for the current metadata file.
        This function should be updated as needed and is called after self.open() for each tile
        Default appends '_meta.txt' to the filename (i.e. WriteRequest.uri)
        Appends to attrs to be used for writing metadata
            self.metadata_file                        # Actual file where metadata is stored
            self.metadata_file_describes_this_path    # The specific file described by self.metadata_file

        Reasonable defaults are set for ImageWriter that are 1_Tile=1_file
        This may need to be overwritten if FileNaming(SingleFileFormat=True)
        """

        # '<file>_<tile group>' without the two '.ome.zarr' suffixes, which carried no information.
        # Must stay unique per tile: mesoSPIM_ImageWriter.write_metadata() opens it with 'w'.
        uri = Path(self.req.uri)
        name = f"{self.acquisition_stem(uri)}_{self.omezarr_group_name.removesuffix('.ome.zarr')}"
        self.metadata_file = str(uri.with_name(name + '_meta.txt'))
        self.metadata_file_describes_this_path = Path(self.current_acquire_file_path).as_posix()

        # Placeholder prior to adding data processing plugins
        self.MIP_path = uri.with_name('MAX_' + name + '.tif').as_posix()

    def _wait_for_background_writers(self):
        for i, (proc, shm_name) in enumerate(self._background_writers):
            start = time.time()

            while proc.is_alive():
                proc.join(timeout=30)

                if proc.is_alive():
                    logger.warning(
                        "OME-Zarr writer process %d still alive after %.1f s "
                        "(pid=%s, exitcode=%s)",
                        i,
                        time.time() - start,
                        proc.pid,
                        proc.exitcode,
                    )

            if proc.exitcode == 0:
                logger.info("OME-Zarr writer process %d exited after %.1f s, exitcode=0", i, time.time() - start)
            else:  # crashed: that stack's data are missing or incomplete
                logger.error("OME-Zarr writer process %d (pid=%s) FAILED, exitcode=%s: its stack is likely "
                             "missing or incomplete; see the terminal for its traceback",
                             i, proc.pid, proc.exitcode)

            # Now its shm can be safely unlinked
            try:
                shm = shared_memory.SharedMemory(name=shm_name)
                shm.close()
                shm.unlink()
            except FileNotFoundError:
                # Already cleaned or never created
                pass
            except Exception:
                logger.exception("Error cleaning shared memory for %s", shm_name)

            # clear the list so we don't double-join/unlink
        self._background_writers.clear()