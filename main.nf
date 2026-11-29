process FASTQC {
    tag "$sample"
    cpus 2

    input:
    tuple val(sample), path(read1), path(read2)

    output:
    path '*_fastqc.zip'

    script:
    """
    fastqc --threads ${task.cpus} '${read1}' '${read2}'
    """
}

process MULTIQC {
    publishDir params.outdir, mode: 'copy', overwrite: true

    input:
    path archives

    output:
    path 'multiqc_report.html'
    path 'multiqc_data'

    script:
    """
    multiqc --module fastqc --data-format json .
    """
}

workflow {
    samplesheet = file(params.samplesheet, checkIfExists: true)
    reads = channel.fromPath(samplesheet)
        .splitCsv(header: true)
        .map { row ->
            tuple(
                row.sample,
                file(samplesheet.parent.resolve(row.read1), checkIfExists: true),
                file(samplesheet.parent.resolve(row.read2), checkIfExists: true)
            )
        }

    FASTQC(reads)
    MULTIQC(FASTQC.out.collect())
}
