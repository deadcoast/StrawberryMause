        sequence_ = batch.batch_sequence;
        total_ = batch.transaction_event_count;
        source_count_ = batch.source_event_count;
        consumed_ = 0;
        targets_ = batch.flags & 48u;
        append_ = append;
        capture_ = capture;
