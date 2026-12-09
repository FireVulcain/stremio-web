// Fork addition: the thumbnail shown in the seek-bar tooltip. See CUSTOM.md
// ("Chantier miniatures").
//
// A thumbnail already shown on this page appears at once. Otherwise it is asked
// for only once the cursor has stayed `delayMs` (300 ms by default) on the
// bar: a quick sweep asks for nothing. A placeholder shows meanwhile.

import React, { useEffect, useReducer, useRef, useState } from 'react';
import type { ThumbController } from './ThumbController';
import { gridPosition } from './thumbLogic';
import styles from './SeekThumbnail.less';

type Props = {
    controller: ThumbController | null | undefined,
    // Hovered time in ms, null when the cursor is not on the bar.
    time: number | null,
    aspect?: number,
};

const SeekThumbnail = ({ controller, time, aspect = 16 / 9 }: Props) => {
    const [, refresh] = useReducer((n: number) => n + 1, 0);
    const [image, setImage] = useState<{ position: number, src: string } | null>(null);
    const [waiting, setWaiting] = useState(false);
    const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
    const ratio = useRef(aspect);

    useEffect(() => controller?.subscribe(refresh) as (() => void) | undefined, [controller]);

    const position = controller && time !== null ? gridPosition(time, controller.gridMs) : null;

    useEffect(() => {
        if (timer.current !== null) clearTimeout(timer.current);
        timer.current = null;
        if (!controller || position === null) {
            setWaiting(false);
            return;
        }
        const known = controller.cached(position);
        if (known !== undefined) {
            setImage({ position, src: known });
            setWaiting(false);
            controller.logCacheHit(position);
            return;
        }
        if (!controller.canExtract()) {
            setWaiting(false);
            return;
        }
        setWaiting(true);
        let live = true;
        timer.current = setTimeout(() => {
            timer.current = null;
            controller.load(position).then((src) => {
                if (!live) return;
                setWaiting(false);
                if (src !== null) setImage({ position, src });
            });
        }, controller.delayMs);
        return () => {
            live = false;
        };
    }, [controller, position]);

    // The cursor left the bar: abort the request in flight.
    useEffect(() => {
        if (time === null) controller?.cancel('left');
    }, [controller, time === null]); // eslint-disable-line react-hooks/exhaustive-deps

    if (!controller || !controller.shown || position === null) return null;
    const current = image !== null && image.position === position ? image.src : null;
    if (current === null && !waiting) return null;
    return (
        <div className={styles['thumbnail']} style={{ aspectRatio: String(ratio.current) }}>
            {
                current !== null ?
                    <img className={styles['image']} src={current} alt={''} onLoad={(event) => {
                        const { naturalWidth, naturalHeight } = event.currentTarget;
                        if (naturalWidth > 0 && naturalHeight > 0) ratio.current = naturalWidth / naturalHeight;
                    }} />
                    :
                    <div className={styles['placeholder']}>
                        {image !== null ? <img className={styles['stale']} src={image.src} alt={''} /> : null}
                        {waiting ? <div className={styles['pulse']} /> : null}
                    </div>
            }
        </div>
    );
};

export default SeekThumbnail;
