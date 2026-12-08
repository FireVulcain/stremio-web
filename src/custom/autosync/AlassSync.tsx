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

const AlassSync = ({ state, label, title, modeLabel, modeTitle, onClick, onModeChange, compact }: Props) => {
    const icon = ICONS[state];
    const syncing = state === 'syncing';

    return (
        <div className={classNames(styles['alass-sync'], { [styles['compact']]: compact })}>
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
        </div>
    );
};

export default React.memo(AlassSync);
