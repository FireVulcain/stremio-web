// Fork addition: subtitle sync with the local alass service. See CUSTOM.md.

import React from 'react';
import classNames from 'classnames';
import Icon from '@stremio/stremio-icons/react';
import { Button } from 'stremio/components';
import type { AlassSyncProps } from './useAlassSync';
import styles from './AlassSync.less';

type Props = AlassSyncProps & {
    compact?: boolean,
};

const ICONS: Record<AlassSyncProps['state'], string | null> = {
    offline: 'reset',
    idle: 'rotate',
    syncing: null,
    done: 'checkmark',
    error: 'reset',
};

// Each row only with its feature on (src/custom/features.ts): Meilleur FR
// ("bestFr", best is null when off) and the sync ("alassSync").
const AlassSync = ({ best, syncEnabled, state, label, title, modeLabel, modeTitle, onClick, onModeChange, compact }: Props) => {
    const icon = ICONS[state];
    const syncing = state === 'syncing';
    const bestIcon = best ? ICONS[best.state] : null;
    const bestSyncing = best?.state === 'syncing';

    return (
        <div className={classNames(styles['alass-sync'], { [styles['compact']]: compact })}>
            {best ? <div className={styles['row']}>
                <Button
                    className={classNames(styles['sync-button'], styles['best-button'], styles[best.state])}
                    title={best.title}
                    aria-busy={bestSyncing}
                    onClick={best.onClick}
                >
                    {bestSyncing ? <div className={styles['spinner']} /> : null}
                    {bestIcon ? <Icon className={styles['icon']} name={bestIcon === 'rotate' ? 'subtitles' : bestIcon} /> : null}
                    <div className={styles['label']}>{best.label}</div>
                </Button>
            </div> : null}
            {syncEnabled ? <div className={styles['row']}>
                <Button
                    className={classNames(styles['sync-button'], styles[state])}
                    title={title}
                    aria-busy={syncing}
                    onClick={onClick}
                >
                    {syncing ? <div className={styles['spinner']} /> : null}
                    {icon ? <Icon className={styles['icon']} name={icon} /> : null}
                    <div className={styles['label']}>{label}</div>
                </Button>
                <Button
                    className={styles['mode-button']}
                    title={modeTitle}
                    disabled={syncing}
                    onClick={onModeChange}
                >
                    {modeLabel}
                </Button>
            </div> : null}
        </div>
    );
};

export default React.memo(AlassSync);
