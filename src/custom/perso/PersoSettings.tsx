// Fork addition: "Autosync / perso" group of Settings > Player. See CUSTOM.md.

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { MultiselectMenu, TextInput, Toggle } from 'stremio/components';
import { Group, Row } from 'stremio/routes/Settings/components';
import { formatList, loadSettings, parseList, saveSettings, saveVideoScale, VIDEO_SCALE_LABELS, VIDEO_SCALES } from './settings';
import type { VideoScale } from './settings';
import { formatSpeed, readDefaultSpeed, sessionStore } from './speed';
import { BEST_MAX_LIMIT, loadSettings as loadAlassSettings, saveBestSettings } from '../autosync/settings';
import styles from './PersoSettings.less';

// Seek-bar thumbnails (src/custom/thumbs): choices of the menus.
const THUMBS_DELAYS = [150, 200, 300, 500, 800, 1000];
const THUMBS_GRIDS = [5, 10, 15, 20, 30, 60];
const THUMBS_BUDGETS = [50, 100, 200, 300, 500, 1000];

const withValue = (choices: number[], value: number) => (
    choices.includes(value) ? choices : [...choices, value].sort((a, b) => a - b)
);

type ListKey = 'audioBlacklist' | 'audioPreferred' | 'audioMarkers';

type ListFieldProps = {
    list: string[],
    placeholder: string,
    label: string,
    onSave: (list: string[]) => void,
};

// A comma-separated list, saved when the field loses focus or on Enter.
const ListField = ({ list, placeholder, label, onSave }: ListFieldProps) => {
    const [text, setText] = useState(() => formatList(list));

    useEffect(() => {
        setText(formatList(list));
    }, [list]);

    const save = useCallback(() => {
        const parsed = parseList(text);
        onSave(parsed);
        setText(formatList(parsed));
    }, [text, onSave]);

    return (
        <TextInput
            className={styles['list-field']}
            value={text}
            placeholder={placeholder}
            aria-label={label}
            onChange={(event: React.ChangeEvent<HTMLInputElement>) => setText(event.target.value)}
            onBlur={save}
            onSubmit={save}
        />
    );
};

const PersoSettings = () => {
    const { t } = useTranslation();
    const [settings, setSettings] = useState(() => loadSettings());
    const { videoScale } = settings;
    const startSpeed = useMemo(() => readDefaultSpeed(sessionStore()), []);

    const update = useCallback((changes: Parameters<typeof saveSettings>[0]) => {
        saveSettings(changes);
        setSettings(loadSettings());
    }, []);

    const saveList = useMemo(() => {
        const save = (key: ListKey) => (list: string[]) => update({ [key]: list });
        return { audioBlacklist: save('audioBlacklist'), audioPreferred: save('audioPreferred'), audioMarkers: save('audioMarkers') };
    }, [update]);

    const videoScaleSelect = useMemo(() => ({
        options: VIDEO_SCALES.map((scale) => ({ value: scale, label: t(VIDEO_SCALE_LABELS[scale]) })),
        value: videoScale,
        title: () => t(VIDEO_SCALE_LABELS[videoScale]),
        onSelect: (value: VideoScale) => {
            if (!VIDEO_SCALES.includes(value)) return;
            saveVideoScale(value);
            setSettings(loadSettings());
        },
    }), [videoScale, t]);

    // Meilleur FR (src/custom/autosync): stored with the sync settings.
    const [alass, setAlass] = useState(() => loadAlassSettings());
    const bestAutoToggle = useMemo(() => ({
        checked: alass.bestAuto,
        onClick: () => {
            saveBestSettings({ bestAuto: !alass.bestAuto });
            setAlass(loadAlassSettings());
        },
    }), [alass.bestAuto]);
    const bestMaxSelect = useMemo(() => ({
        options: Array.from({ length: BEST_MAX_LIMIT }, (_, i) => ({ value: String(i + 1), label: String(i + 1) })),
        value: String(alass.bestMax),
        title: () => String(alass.bestMax),
        onSelect: (value: string) => {
            const count = Number(value);
            if (!Number.isInteger(count) || count < 1 || count > BEST_MAX_LIMIT) return;
            saveBestSettings({ bestMax: count });
            setAlass(loadAlassSettings());
        },
    }), [alass.bestMax]);

    const audioAutoToggle = useMemo(() => ({
        checked: settings.audioAuto,
        onClick: () => update({ audioAuto: !settings.audioAuto }),
    }), [settings.audioAuto, update]);

    const thumbsToggle = useMemo(() => ({
        checked: settings.thumbsEnabled,
        onClick: () => update({ thumbsEnabled: !settings.thumbsEnabled }),
    }), [settings.thumbsEnabled, update]);
    const thumbsTorrentsToggle = useMemo(() => ({
        checked: settings.thumbsTorrents,
        onClick: () => update({ thumbsTorrents: !settings.thumbsTorrents }),
    }), [settings.thumbsTorrents, update]);
    const numberSelect = useCallback((choices: number[], value: number, unit: string,
        save: (value: number) => void) => ({
        options: withValue(choices, value).map((choice) => ({ value: String(choice), label: `${choice}${unit}` })),
        value: String(value),
        title: () => `${value}${unit}`,
        onSelect: (picked: string) => {
            const number = Number(picked);
            if (Number.isInteger(number)) save(number);
        },
    }), []);
    const thumbsDelaySelect = useMemo(() => numberSelect(THUMBS_DELAYS, settings.thumbsDelayMs, ' ms',
        (value) => update({ thumbsDelayMs: value })), [numberSelect, settings.thumbsDelayMs, update]);
    const thumbsGridSelect = useMemo(() => numberSelect(THUMBS_GRIDS, settings.thumbsGridS, ' s',
        (value) => update({ thumbsGridS: value })), [numberSelect, settings.thumbsGridS, update]);
    const thumbsBudgetSelect = useMemo(() => numberSelect(THUMBS_BUDGETS, settings.thumbsBudget, '',
        (value) => update({ thumbsBudget: value })), [numberSelect, settings.thumbsBudget, update]);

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
            <Row
                rowId={'persoBestAuto'}
                label={'Meilleur FR automatique'}
                description={'Au chargement d\'une vidéo dont la piste de référence est indexée (Matroska avec durées) : teste les sous-titres FR des addons (OpenSubtitles d\'abord), sélectionne le meilleur déjà synchronisé. Jamais par-dessus un choix fait à la main.'}
            >
                <Toggle aria-label={'Meilleur FR automatique'} {...bestAutoToggle} />
            </Row>
            <Row
                rowId={'persoBestMax'}
                label={'Meilleur FR : candidats testés'}
                description={'Nombre maximum de sous-titres FR téléchargés et testés par recherche (le service plafonne à 10).'}
                control={'wide'}
            >
                <MultiselectMenu className={'multiselect'} portal={true} {...bestMaxSelect} />
            </Row>
            <Row
                rowId={'persoAudioAuto'}
                label={'Piste audio automatique'}
                description={'À chaque vidéo : une langue préférée, sinon la langue audio de Stremio (réglage Audio plus haut), sinon la première piste hors liste noire. Jamais une langue de la liste noire. Un choix à la main vaut pour la vidéo en cours seulement.'}
            >
                <Toggle aria-label={'Piste audio automatique'} {...audioAutoToggle} />
            </Row>
            <Row
                rowId={'persoAudioBlacklist'}
                label={'Langues exclues'}
                description={'Codes ou noms de langue, séparés par des virgules (rus, ukr). Si toutes les pistes sont exclues, le choix de Stremio reste et un message le signale.'}
                control={'wide'}
                stackOnPhone={true}
            >
                <ListField list={settings.audioBlacklist} placeholder={'aucune'} label={'Langues exclues'} onSave={saveList.audioBlacklist} />
            </Row>
            <Row
                rowId={'persoAudioPreferred'}
                label={'Langues préférées'}
                description={'Dans l\'ordre : la première présente l\'emporte (ex. jpn, kor, eng). Vide : la langue audio de Stremio décide.'}
                control={'wide'}
                stackOnPhone={true}
            >
                <ListField list={settings.audioPreferred} placeholder={'aucune'} label={'Langues préférées'} onSave={saveList.audioPreferred} />
            </Row>
            <Row
                rowId={'persoAudioMarkers'}
                label={'Marqueurs de doublage russe'}
                description={'Une piste sans langue (« und ») est prise pour du russe si son titre contient du cyrillique ou un de ces mots (mot entier, casse ignorée).'}
                control={'wide'}
                stackOnPhone={true}
            >
                <ListField list={settings.audioMarkers} placeholder={'aucun'} label={'Marqueurs de doublage russe'} onSave={saveList.audioMarkers} />
            </Row>
            <Row
                rowId={'persoThumbs'}
                label={'Miniatures de la barre de lecture'}
                description={'Aperçu de l\'image au survol de la barre. Lu à la demande par le service, une image clé à la fois, seulement pour les fichiers indexés (Matroska avec sommaire, MP4). Pris en compte à la vidéo suivante.'}
            >
                <Toggle aria-label={'Miniatures de la barre de lecture'} {...thumbsToggle} />
            </Row>
            <Row
                rowId={'persoThumbsDelay'}
                label={'Miniatures : arrêt du curseur'}
                description={'Temps d\'arrêt du curseur sur la barre avant d\'aller chercher une miniature. Un balayage rapide ne déclenche rien.'}
                control={'wide'}
            >
                <MultiselectMenu className={'multiselect'} portal={true} {...thumbsDelaySelect} />
            </Row>
            <Row
                rowId={'persoThumbsGrid'}
                label={'Miniatures : grille'}
                description={'Les positions sont arrondies à cette grille : une miniature sert à tout l\'intervalle et se garde en cache.'}
                control={'wide'}
            >
                <MultiselectMenu className={'multiselect'} portal={true} {...thumbsGridSelect} />
            </Row>
            <Row
                rowId={'persoThumbsBudget'}
                label={'Miniatures : requêtes par vidéo'}
                description={'Au-delà, plus de nouvelles miniatures pour la vidéo (le service plafonne à 2000) ; celles déjà en cache restent affichées.'}
                control={'wide'}
            >
                <MultiselectMenu className={'multiselect'} portal={true} {...thumbsBudgetSelect} />
            </Row>
            <Row
                rowId={'persoThumbsTorrents'}
                label={'Miniatures : torrents'}
                description={'Aussi pour les torrents lus par le streaming server. Désactivé par défaut : chaque miniature lui fait télécharger des pièces, au détriment du préchargement de la vidéo en cours.'}
            >
                <Toggle aria-label={'Miniatures : torrents'} {...thumbsTorrentsToggle} />
            </Row>
        </Group>
    );
};

export default PersoSettings;
