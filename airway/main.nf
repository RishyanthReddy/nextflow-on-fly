nextflow.enable.dsl = 2

process SALMON_INDEX {
    cpus 4
    memory '8 GB'

    input:
    path transcripts

    output:
    path 'salmon-index'

    script:
    """
    salmon index -t '${transcripts}' -i salmon-index -p ${task.cpus} --gencode
    """
}

process FASTQC {
    tag "${sample}"
    cpus 2
    memory '1 GB'

    input:
    tuple val(sample), path(read1), path(read2)

    output:
    path '*_fastqc.zip'

    script:
    """
    fastqc --threads ${task.cpus} '${read1}' '${read2}'
    """
}

process SALMON {
    tag "${sample}"
    cpus 2
    memory '4 GB'
    publishDir "${params.outdir}/salmon", mode: 'copy'

    input:
    tuple val(sample), path(read1), path(read2)
    path index

    output:
    path "${sample}", emit: quant

    script:
    """
    salmon quant -i '${index}' -l A -1 '${read1}' -2 '${read2}' --validateMappings --seqBias --gcBias -p ${task.cpus} -o '${sample}'
    """
}

process MULTIQC {
    publishDir params.outdir, mode: 'copy'

    input:
    path qc
    path quant

    output:
    path 'multiqc_report.html'
    path 'multiqc_data'

    script:
    """
    multiqc --module fastqc --module salmon --data-format json .
    """
}

process DIFFERENTIAL_EXPRESSION {
    cpus 2
    memory '4 GB'
    publishDir "${params.outdir}/differential", mode: 'copy'

    input:
    path design
    path transcripts
    path quant
    path analysis

    output:
    path 'gene-counts.tsv'
    path 'differential-expression.tsv'
    path 'pca.png'
    path 'session-info.txt'

    script:
    """
    Rscript '${analysis}' '${design}' '${transcripts}'
    """
}

workflow {
    if (!params.samplesheet || !params.transcripts || !params.outdir) {
        error 'Set --samplesheet, --transcripts and --outdir.'
    }
    design = file(params.samplesheet, checkIfExists: true)
    transcripts = file(params.transcripts, checkIfExists: true)
    reads = channel.fromPath(design).splitCsv(header: true).map { row ->
        tuple(row.sample, file(row.read1, checkIfExists: true), file(row.read2, checkIfExists: true))
    }
    SALMON_INDEX(transcripts)
    FASTQC(reads)
    SALMON(reads, SALMON_INDEX.out)
    quant = SALMON.out.quant.collect()
    MULTIQC(FASTQC.out.collect(), quant)
    if (params.differential) {
        DIFFERENTIAL_EXPRESSION(design, transcripts, quant, file("${projectDir}/differential.R"))
    }
}
