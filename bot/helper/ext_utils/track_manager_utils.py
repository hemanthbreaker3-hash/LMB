"""Pure helpers for deterministic Track Manager FFmpeg stream selection."""


def is_primary_video_stream(stream):
    """Return True for actual video streams, excluding cover-art attached_pic streams."""
    if not isinstance(stream, dict) or stream.get("codec_type") != "video":
        return False
    disposition = stream.get("disposition") or {}
    return not bool(disposition.get("attached_pic", 0))


def build_stream_map_args(
    audio_order,
    selected_audio,
    audio_input_map,
    audio_tracks,
    sub_order,
    selected_sub,
    sub_input_map,
    sub_tracks,
    preserve_attachments=False,
):
    """Build explicit FFmpeg maps containing only selected audio/subtitle tracks.

    ``audio_input_map`` and ``sub_input_map`` map the UI track position to
    ``(input_index, stream_specifier)``. FFmpeg's explicit ``-map`` mode means
    unselected streams cannot be auto-selected by the muxer.
    """
    selected_audio = set(selected_audio or ())
    selected_sub = set(selected_sub or ())
    # Capital V maps only real video streams (excludes attached_pic cover art
    # that can break MKV remuxing or trimmed-video stream verification).
    args = ["-map", "0:V?"]

    audio_count = 0
    for pos in audio_order:
        if pos not in selected_audio or not 0 <= pos < len(audio_tracks):
            continue
        input_index, stream_ref = audio_input_map.get(
            pos, (0, str(audio_tracks[pos]["index"]))
        )
        args.extend(["-map", f"{input_index}:{stream_ref}"])
        audio_count += 1

    subtitle_count = 0
    for pos in sub_order:
        if pos not in selected_sub or not 0 <= pos < len(sub_tracks):
            continue
        input_index, stream_ref = sub_input_map.get(
            pos, (0, str(sub_tracks[pos]["index"]))
        )
        args.extend(["-map", f"{input_index}:{stream_ref}"])
        subtitle_count += 1

    if preserve_attachments:
        args.extend(["-map", "0:t?"])

    # Explicitly disable data streams and any stream type whose selection is empty.
    args.append("-dn")
    if audio_count == 0:
        args.append("-an")
    if subtitle_count == 0:
        args.append("-sn")
    return args, audio_count, subtitle_count


def selected_track_counts(audio_order, selected_audio, audio_tracks,
                          sub_order, selected_sub, sub_tracks):
    """Return the expected output audio and subtitle stream counts."""
    audio = sum(1 for pos in audio_order if pos in selected_audio and 0 <= pos < len(audio_tracks))
    subtitles = sum(1 for pos in sub_order if pos in selected_sub and 0 <= pos < len(sub_tracks))
    return audio, subtitles
