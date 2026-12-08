// Fork addition: "Autosync / perso" group of Settings > Player. See CUSTOM.md.

import React, { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { MultiselectMenu } from 'stremio/components';
import { Group, Row } from 'stremio/routes/Settings/components';
import { loadSettings, saveVideoScale, VIDEO_SCALE_LABELS, VIDEO_SCALES } from './settings';
import type { VideoScale } from './settings';
import { formatSpeed, readDefaultSpeed, sessionStore } from './speed';

const PersoSettings = () => {
    const { t } = useTranslation();
    const [videoScale, setVideoScale] = useState<VideoScale>(() => loadSettings().videoScale);
    const startSpeed = useMemo(() => readDefaultSpeed(sessionStore()), []);

    const videoScaleSelect = useMemo(() => ({
        options: VIDEO_SCALES.map((scale) => ({ value: scale, label: t(VIDEO_SCALE_LABELS[scale]) })),
        value: videoScale,
        title: () => t(VIDEO_SCALE_LABELS[videoScale]),
        onSelect: (value: VideoScale) => {
            if (!VIDEO_SCALES.includes(value)) return;
            saveVideoScale(value);
            setVideoScale(value);
        },
    }), [videoScale, t]);

    return (
        <Group title={'Autosync / perso'}>
            <Row
                rowId={'persoVideoScale'}
                label={'Zoom par défaut'}
                description={'Appliqué à chaque vidéo qui n\'a pas son propre zoom (touche V). Recadré = panscan 1.0 de mpv.'}
                control={'wide'}
            >
                <MultiselectMenu className={'multiselect'} portal={true} {...videoScaleSelect} />
            </Row>
            <Row
                rowId={'persoStartSpeed'}
                label={'Vitesse au démarrage'}
                description={'Celle de mpv.conf (speed=), relevée à la première vidéo après le lancement de Stremio. Chaque vidéo démarre à cette vitesse ; un changement à la main ne passe pas à la suivante.'}
            >
                {startSpeed !== null ? `${formatSpeed(startSpeed)}x` : 'Lue à la première vidéo'}
            </Row>
        </Group>
    );
};

export default PersoSettings;
