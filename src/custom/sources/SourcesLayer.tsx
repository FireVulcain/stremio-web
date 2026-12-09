// Fork addition: sources drawer of the player, and the prompt shown after a
// change of source. See CUSTOM.md ("Chantier tiroir des sources").

import React, { useCallback, useEffect, useRef, useState } from 'react';
import classNames from 'classnames';
import Icon from '@stremio/stremio-icons/react';
import { Button, Transition } from 'stremio/components';
import { debridStatus, sameStream, streamKey } from './sourceSwitch';
import type { SourcesLayerProps } from './useSources';
import styles from './SourcesLayer.less';

type Props = SourcesLayerProps & {
    drawerClassName?: string,
    promptClassName?: string,
};

// French labels of this fork (no translation keys: the fork's UI is French).
const TEXT = {
    title: 'Sources',
    current: 'En cours',
    uncached: 'Pas en cache RD',
    confirm: 'Ajouter et lire',
    cancel: 'Annuler',
    close: 'Fermer',
    loadingAddons: (count: number) => `${count} addon(s) en cours`,
    hint: 'Changer de source garde la position, la vitesse et le zoom.',
    loading: 'Chargement des sources…',
    empty: 'Aucune source proposée par les addons.',
};

const UNCACHED_WARNING = 'Pas en cache sur Real-Debrid : la choisir ajoute ce torrent à ton compte Real-Debrid ' +
    'et lance un téléchargement chez eux. La lecture ne sera possible qu\'une fois ce téléchargement fini.';

type RowProps = {
    stream: Stream,
    addonName: string,
    rank: number,
    current: boolean,
    confirming: boolean,
    onPick: (stream: Stream, addonName: string, rank: number) => void,
    onCancel: () => void,
};

const Row = ({ stream, addonName, rank, current, confirming, onPick, onCancel }: RowProps) => {
    const status = debridStatus(stream);
    const name = stream.name || addonName;
    const onClick = useCallback(() => onPick(stream, addonName, rank), [onPick, stream, addonName, rank]);
    return (
        <div className={classNames(styles['row'], { [styles['current']]: current, [styles['uncached']]: status === 'uncached' })}>
            <Button className={styles['stream']} title={addonName} onClick={onClick} aria-current={current ? 'true' : undefined}>
                <div className={styles['info']}>
                    <div className={styles['heading']}>
                        <div className={styles['name']} title={name}>{name}</div>
                        {current ? <div className={styles['flag']}>{TEXT.current}</div> : null}
                        {status === 'uncached' ? <div className={classNames(styles['flag'], styles['warning'])}>{TEXT.uncached}</div> : null}
                    </div>
                    {stream.description ? <div className={styles['description']}>{stream.description}</div> : null}
                </div>
                <Icon className={styles['icon']} name={current ? 'checkmark' : status === 'uncached' ? 'warning' : 'play'} />
            </Button>
            {
                confirming ?
                    <div className={styles['confirm']} role={'alertdialog'}>
                        <div className={styles['confirm-text']}>{UNCACHED_WARNING}</div>
                        <div className={styles['confirm-buttons']}>
                            <Button className={styles['confirm-yes']} onClick={onClick}>{TEXT.confirm}</Button>
                            <Button className={styles['confirm-no']} onClick={onCancel}>{TEXT.cancel}</Button>
                        </div>
                    </div>
                    :
                    null
            }
        </div>
    );
};

const SourcesLayer = ({ open, groups, loadingCount, total, loaded, current, onSelect, onClose, prompt, drawerClassName, promptClassName }: Props) => {
    // Key of the uncached source waiting for a confirmation.
    const [confirming, setConfirming] = useState<string | null>(null);
    const listRef = useRef<HTMLDivElement>(null);

    useEffect(() => {
        if (!open) setConfirming(null);
    }, [open]);

    // The current source in view when the list arrives.
    const hasCurrent = groups.some((group) => group.streams.some((stream) => sameStream(stream, current)));
    useEffect(() => {
        if (open && hasCurrent) listRef.current?.querySelector('[aria-current]')?.scrollIntoView({ block: 'center' });
    }, [open, hasCurrent]);

    const onPick = useCallback((stream: Stream, addonName: string, rank: number) => {
        const key = streamKey(stream) ?? '';
        if (!sameStream(stream, current) && debridStatus(stream) === 'uncached' && confirming !== key) {
            setConfirming(key);
            return;
        }
        setConfirming(null);
        onSelect(stream, addonName, rank);
    }, [confirming, current, onSelect]);
    const onCancel = useCallback(() => setConfirming(null), []);
    const onMouseDown = (event: React.MouseEvent) => event.stopPropagation();

    let rank = 0;
    return (
        <React.Fragment>
            <Transition when={open} name={'slide-left'}>
                <div className={classNames(drawerClassName, styles['drawer'])} onMouseDown={onMouseDown}>
                    <div className={styles['header']}>
                        <div className={styles['title']}>{TEXT.title}</div>
                        {loadingCount > 0 ? <div className={styles['loading']}>{TEXT.loadingAddons(loadingCount)}</div> : null}
                        <Button className={styles['close']} title={TEXT.close} onClick={onClose}>
                            <Icon className={styles['icon']} name={'chevron-forward'} />
                        </Button>
                    </div>
                    <div className={styles['hint']}>{TEXT.hint}</div>
                    <div ref={listRef} className={styles['list']}>
                        {
                            !loaded || (total === 0 && loadingCount > 0) ?
                                <div className={styles['message']}>{TEXT.loading}</div>
                                :
                                total === 0 ?
                                    <div className={styles['message']}>{TEXT.empty}</div>
                                    :
                                    groups.map(({ addon, name, streams }) => (
                                        <section key={addon.transportUrl} className={styles['group']} aria-label={name}>
                                            <div className={styles['group-label']}>{name}</div>
                                            {
                                                streams.map((stream, index) => {
                                                    rank += 1;
                                                    const key = streamKey(stream) ?? `${addon.transportUrl}:${index}`;
                                                    return (
                                                        <Row
                                                            key={key}
                                                            stream={stream}
                                                            addonName={name}
                                                            rank={rank}
                                                            current={sameStream(stream, current)}
                                                            confirming={confirming === streamKey(stream)}
                                                            onPick={onPick}
                                                            onCancel={onCancel}
                                                        />
                                                    );
                                                })
                                            }
                                        </section>
                                    ))
                        }
                    </div>
                </div>
            </Transition>
            {
                prompt !== null ?
                    <div className={classNames(promptClassName, styles['prompt'])} onMouseDown={onMouseDown} role={'status'}>
                        <div className={styles['prompt-text']}>{prompt.message}</div>
                        <div className={styles['prompt-buttons']}>
                            {prompt.actionLabel !== null ? <Button className={styles['prompt-action']} onClick={prompt.onAction}>{prompt.actionLabel}</Button> : null}
                            <Button className={styles['prompt-dismiss']} onClick={prompt.onDismiss}>{TEXT.close}</Button>
                        </div>
                    </div>
                    :
                    null
            }
        </React.Fragment>
    );
};

export default SourcesLayer;
